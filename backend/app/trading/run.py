"""Paper trader process.

    python -m app.trading.run live                      # long-running; trades each market day
    python -m app.trading.run replay --date 2026-10-09  # replays a stored day through the same pipeline

The dashboard only reads what this process writes; stopping the dashboard never
affects trading, and this process recovers open positions from the database on restart.
"""

import argparse
import json
import logging
import queue
import signal
import sys
import time as systime
from datetime import date, datetime, time, timedelta

from app.config import settings
from app.db import connect
from app.market.calendar import IST, SESSION_CLOSE, SESSION_OPEN, is_trading_day
from app.research.costs import CostModel
from app.research.data import load_bars
from app.research.universe import InPlayFilter
from app.strategies import build_strategy
from app.trading.candles import BarBuilder
from app.trading.execution import OrderManager, build_executor
from app.trading.feeds import KiteTickFeed, replay_ticks
from app.trading.risk import RiskConfig
from app.trading.session import Instrument, PaperSession
from app.trading.store import PaperStore

log = logging.getLogger("trader")

PRE_OPEN_START = time(8, 55)
LOOP_END = time(15, 31)
HEARTBEAT_SECONDS = 10


class Stop(Exception):
    pass


_stop_requested = False


def _request_stop(*_):
    global _stop_requested
    _stop_requested = True


def now_ist() -> datetime:
    return datetime.now(IST)


def load_instruments(symbols: list[str]) -> dict[str, Instrument]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT tradingsymbol, id, instrument_token, intraday_short_eligible
            FROM instruments WHERE exchange = 'NSE' AND is_active AND tradingsymbol = ANY(%s)
            """,
            (symbols,),
        ).fetchall()
    found = {r["tradingsymbol"]: r for r in rows}
    missing = sorted(set(symbols) - set(found))
    if missing:
        raise SystemExit(f"Unknown or inactive symbols: {', '.join(missing)} (run sync-instruments)")
    return found


def build_session(store: PaperStore, kind: str, day: date, replay_date: date | None = None):
    symbols = settings.trading_symbol_list
    if not symbols:
        raise SystemExit("Set TRADING_SYMBOLS in .env (comma-separated NSE symbols)")
    if settings.trading_market_symbol and settings.trading_market_symbol not in symbols:
        symbols = symbols + [settings.trading_market_symbol]  # data only; the screener never selects it
    strategy = build_strategy(settings.trading_strategy, **json.loads(settings.trading_strategy_params))
    rows = load_instruments(symbols)
    instruments = {s: Instrument(s, r["id"], bool(r["intraday_short_eligible"])) for s, r in rows.items()}
    risk = RiskConfig.from_settings(allow_shorts=settings.allow_short_selling)
    costs = CostModel()
    tf = settings.trading_timeframe
    history_end = day if kind == "live_data" else day - timedelta(days=1)
    history = load_bars(symbols, tf, day - timedelta(days=settings.trading_warmup_days * 2), history_end)
    store.create_run(kind, strategy.describe(), symbols, tf, risk, replay_date)
    in_play = None
    if settings.trading_in_play_top:
        in_play = InPlayFilter(top_n=settings.trading_in_play_top, select_bar=settings.trading_in_play_bar,
                               min_rvol=settings.trading_in_play_min_rvol,
                               min_abs_gap_pct=settings.trading_in_play_min_gap_pct,
                               rank_by=settings.trading_in_play_rank,
                               max_drift_pct=settings.trading_in_play_max_drift_pct,
                               min_signed_gap_pct=settings.trading_in_play_min_signed_gap_pct,
                               max_market_gap_pct=settings.trading_in_play_max_market_gap_pct,
                               market_symbol=settings.trading_market_symbol,
                               min_turnover_cr=settings.trading_in_play_min_turnover_cr)
    session = PaperSession(strategy, instruments, risk, OrderManager(build_executor(costs), store), store, tf, costs,
                           history, allow_shorts=settings.allow_short_selling, in_play=in_play)
    tokens = {int(r["instrument_token"]): s for s, r in rows.items()}
    return session, tokens


def _process(tick, session: PaperSession, store: PaperStore, b1: BarBuilder, btf: BarBuilder, source: str,
             skip_before: datetime | None = None):
    inst = session.instruments.get(tick.symbol)
    if inst is None:
        return
    one_min = b1.on_tick(tick.symbol, tick.price, tick.ts, tick.cum_volume)
    store.save_bars(inst.instrument_id, "1m", [b for b in one_min if not _partial(b, skip_before)], source)
    for bar in btf.on_tick(tick.symbol, tick.price, tick.ts, tick.cum_volume):
        if _partial(bar, skip_before):
            continue  # started mid-bucket: this bar is missing earlier ticks
        store.save_bars(inst.instrument_id, session.timeframe, [bar], source)
        session.on_bar(bar)
    session.on_tick(tick.symbol, tick.price, tick.ts)


def _partial(bar, skip_before: datetime | None) -> bool:
    return skip_before is not None and bar.ts < skip_before


def _flush(now: datetime, session: PaperSession, store: PaperStore, b1: BarBuilder, btf: BarBuilder, source: str,
           skip_before: datetime | None = None):
    for bar in b1.flush(now):
        if not _partial(bar, skip_before):
            store.save_bars(session.instruments[bar.symbol].instrument_id, "1m", [bar], source)
    for bar in btf.flush(now):
        if _partial(bar, skip_before):
            continue
        store.save_bars(session.instruments[bar.symbol].instrument_id, session.timeframe, [bar], source)
        session.on_bar(bar)
    session.on_clock(now)


# --- replay ------------------------------------------------------------------

def run_replay(day: date) -> dict:
    if not is_trading_day(day):
        raise SystemExit(f"{day} is not an NSE trading day")
    store = PaperStore()
    session, _ = build_session(store, "replay", day, replay_date=day)
    symbols = list(session.instruments)
    bars = load_bars(symbols, "1m", day, day)
    minutes = 1
    if bars.empty:
        bars = load_bars(symbols, session.timeframe, day, day)
        minutes = session.minutes
    if bars.empty:
        store.finish_run("failed")
        raise SystemExit(f"No candles stored for {day}; run backfill with --timeframe 1m first")

    b1, btf = BarBuilder(1, grace_seconds=0), BarBuilder(session.minutes, grace_seconds=0)
    for tick in replay_ticks(bars, minutes):
        _flush(tick.ts, session, store, b1, btf, "paper_replay")
        _process(tick, session, store, b1, btf, "paper_replay")
    end = datetime.combine(day, SESSION_CLOSE, IST)
    _flush(end, session, store, b1, btf, "paper_replay")
    snap = session.snapshot(end)
    store.heartbeat("completed", snap)
    store.finish_run("completed")
    return {"run_id": str(store.run_id), "trades": snap["trades_today"], "realized": snap["realized_today"]}


# --- live --------------------------------------------------------------------

def report(status: str, **detail) -> None:
    try:
        PaperStore.service_status("trader", status, detail)
    except Exception:  # noqa: BLE001 - status reporting must never stop trading
        log.exception("Could not write trader status")


def _sleep_until(target: datetime, status: str = "sleeping", **detail) -> None:
    while not _stop_requested and now_ist() < target:
        report(status, until=target, **detail)
        systime.sleep(min(30.0, max((target - now_ist()).total_seconds(), 0.5)))
    if _stop_requested:
        raise Stop


def run_live_day(day: date) -> None:
    from app.kite.auth import LoginError, authenticated_client, current_session
    from app.kite.historical import backfill_symbol

    while current_session() is None:
        log.warning("No Kite session; log in at http://127.0.0.1:8000/auth/kite/login")
        _sleep_until(now_ist() + timedelta(seconds=30), "waiting_for_login")
        if now_ist().time() >= LOOP_END:
            return

    kite = authenticated_client()
    report("warming_up", symbols=settings.trading_symbol_list)
    for sym in settings.trading_symbol_list:
        try:
            backfill_symbol(kite, sym, settings.trading_timeframe, day - timedelta(days=settings.trading_warmup_days * 2), day)
        except (LookupError, LoginError) as e:
            log.error("Warm-up backfill failed for %s: %s", sym, e)

    store = PaperStore()
    session, tokens = build_session(store, "live_data", day)
    session.restore(store.live_state(day), day)
    session.prime_session(day)
    feed = KiteTickFeed(current_session()["access_token"], tokens)
    feed.start()
    started = now_ist()
    # Bars whose bucket began before the feed started are partial; never trade or store them.
    skip_before = started if started > datetime.combine(day, SESSION_OPEN, IST) else None
    b1, btf = BarBuilder(1), BarBuilder(session.minutes)
    open_dt = datetime.combine(day, SESSION_OPEN, IST)
    close_dt = datetime.combine(day, SESSION_CLOSE, IST)
    last_beat = 0.0
    status = "running"
    try:
        while not _stop_requested:
            now = now_ist()
            if now.time() >= LOOP_END:
                break
            try:
                tick = feed.ticks.get(timeout=0.5)
                if open_dt <= tick.ts < close_dt:
                    _process(tick, session, store, b1, btf, "websocket", skip_before)
            except queue.Empty:
                pass
            now = now_ist()
            _flush(now, session, store, b1, btf, "websocket", skip_before)
            if open_dt <= now < close_dt:
                ages = [(now - t).total_seconds() for t in session.last_tick_at.values()]
                freshest = min(ages) if ages else None
                ok = feed.connected.is_set() and freshest is not None and freshest <= settings.stale_data_seconds
                if now - open_dt < timedelta(seconds=settings.stale_data_seconds):
                    ok = ok or feed.connected.is_set()  # give the feed time to deliver the first ticks
                session.set_data_ok(ok, now, {"connected": feed.connected.is_set(), "freshest_tick_age_s": freshest,
                                              "error": feed.last_error})
            if systime.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                last_beat = systime.monotonic()
                store.heartbeat(status, {**session.snapshot(now), "feed_connected": feed.connected.is_set(),
                                         "feed_error": feed.last_error})
                report("running", run_id=store.run_id)
            if feed.failed.is_set():
                status = "failed"
                store.system_event("trader", "feed_failed", "critical", "Kite ticker stopped reconnecting", {})
                break
    finally:
        feed.stop()
        now = now_ist()
        _flush(now, session, store, b1, btf, "websocket", skip_before)
        final = "failed" if status == "failed" else "stopped" if _stop_requested else "completed"
        store.heartbeat(final, session.snapshot(now))
        store.finish_run(final)


def run_live_forever() -> None:
    while not _stop_requested:
        now = now_ist()
        today = now.date()
        if not is_trading_day(today) or now.time() >= LOOP_END:
            nxt = today + timedelta(days=1)
            while not is_trading_day(nxt):
                nxt += timedelta(days=1)
            log.info("Market closed; sleeping until %s %s", nxt, PRE_OPEN_START)
            _sleep_until(datetime.combine(nxt, PRE_OPEN_START, IST), "market_closed")
            continue
        if now.time() < PRE_OPEN_START:
            _sleep_until(datetime.combine(today, PRE_OPEN_START, IST), "before_open")
            continue
        log.info("Starting paper trading for %s", today)
        run_live_day(today)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.trading.run")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("live", help="paper trade on live Kite market data")
    rp = sub.add_parser("replay", help="replay a stored day through the paper trader")
    rp.add_argument("--date", type=date.fromisoformat, required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from app.migrate import run_migrations

    run_migrations()
    if args.command == "replay":
        print(run_replay(args.date))
        return
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)
    try:
        run_live_forever()
    except Stop:
        log.info("Stopped")
        report("stopped")
        sys.exit(0)
    except Exception as e:
        report("crashed", error=str(e)[:500])
        raise


if __name__ == "__main__":
    main()
