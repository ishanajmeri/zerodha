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
from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pandas as pd

from app.config import settings
from app.db import connect
from app.market.calendar import IST, SESSION_CLOSE, SESSION_OPEN, is_trading_day
from app.research.costs import CostModel
from app.research.data import load_bars
from app.research.universe import InPlayFilter
from app.strategies import build_strategy
from app.trading.candles import Bar, BarBuilder, bucket_start
from app.trading.execution import OrderManager, build_executor
from app.trading.feeds import KiteTickFeed, replay_ticks
from app.trading.news import OrderWinNews
from app.trading.risk import RiskConfig
from app.trading.session import Account, Instrument, PaperSession
from app.trading.store import PaperStore

log = logging.getLogger("trader")

PRE_OPEN_START = time(8, 55)
POOL_START = time(8, 30)  # with a stock pool: building the pool takes ~15 minutes of Kite requests
# Kite logins stay valid until 06:00 the next morning, so the previous day's login can build the day's
# pool overnight; POOL_START then only rebuilds it if that failed.
NIGHT_POOL_AT = time(2, 30)
LOOP_END = time(15, 31)
HEARTBEAT_SECONDS = 10
EXIT_CHECK_SECONDS = 2  # how often an open position checks for a manual exit request from the dashboard
SUSPEND_GAP = timedelta(seconds=20)  # a loop pass normally takes well under a second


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


def mis_leverage(symbols: list[str], day: date) -> dict[str, float]:
    """Each symbol's Zerodha MIS leverage from its latest stock-pool row on or before `day`."""
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT ON (symbol) symbol, mis_leverage FROM stock_pool
            WHERE symbol = ANY(%s) AND pool_date <= %s AND mis_leverage IS NOT NULL
            ORDER BY symbol, pool_date DESC
            """,
            (symbols, day),
        ).fetchall()
    return {r["symbol"]: float(r["mis_leverage"]) for r in rows}


def in_play_from_settings() -> InPlayFilter:
    return InPlayFilter(top_n=settings.trading_in_play_top, select_bar=settings.trading_in_play_bar,
                        min_rvol=settings.trading_in_play_min_rvol,
                        min_abs_gap_pct=settings.trading_in_play_min_gap_pct,
                        rank_by=settings.trading_in_play_rank,
                        max_drift_pct=settings.trading_in_play_max_drift_pct,
                        min_signed_gap_pct=settings.trading_in_play_min_signed_gap_pct,
                        max_market_gap_pct=settings.trading_in_play_max_market_gap_pct,
                        min_market_gap_pct=settings.trading_in_play_min_market_gap_pct,
                        market_symbol=settings.trading_market_symbol,
                        min_turnover_cr=settings.trading_in_play_min_turnover_cr,
                        min_price=settings.trading_in_play_min_price,
                        max_price=settings.trading_in_play_max_price,
                        min_sessions=settings.trading_in_play_min_sessions,
                        exclude_symbols=tuple(settings.trading_in_play_exclude_list),
                        min_noise_strength=settings.trading_in_play_min_noise_strength,
                        min_vwap_ext_pct=settings.trading_in_play_min_vwap_ext_pct,
                        min_trend_gap_pct=settings.trading_in_play_min_trend_gap_pct,
                        max_vwap_ext_pct=settings.trading_in_play_max_vwap_ext_pct,
                        max_change_pct=settings.trading_in_play_max_change_pct,
                        require_red_bar=settings.trading_in_play_require_red_bar,
                        max_market_day_return_pct=settings.trading_in_play_max_market_day_return_pct,
                        min_day_return_pct=settings.trading_in_play_min_day_return_pct,
                        max_day_return_pct=settings.trading_in_play_max_day_return_pct,
                        min_range_pos=settings.trading_in_play_min_range_pos,
                        min_close_vwap_pct=settings.trading_in_play_min_close_vwap_pct)


def pool_filter_from_settings() -> InPlayFilter:
    """The stock pool's checks: POOL_* where set, else the screener's own (TRADING_IN_PLAY_*)."""
    flt = in_play_from_settings()
    pick = lambda pool, own: own if pool is None else pool  # noqa: E731
    return replace(flt, min_turnover_cr=pick(settings.pool_min_turnover_cr, flt.min_turnover_cr),
                   min_price=pick(settings.pool_min_price, flt.min_price),
                   max_price=pick(settings.pool_max_price, flt.max_price),
                   min_sessions=pick(settings.pool_min_sessions, flt.min_sessions))


POOL_WAIT_UNTIL = time(9, 10)  # a trader that doesn't build the pool falls back to the latest one after this


def _wait_for_pool(day: date):
    """For a trader that doesn't build the pool: wait for the pool builder to store `day`'s pool."""
    from app.market.pool import latest_pool

    while True:
        found = latest_pool(day)
        if (found is not None and found[0] == day and found[1]) or now_ist().time() >= POOL_WAIT_UNTIL:
            return found
        _sleep_until(now_ist() + timedelta(seconds=30), "waiting_for_pool")


def trading_symbols(day: date, kite=None) -> list[str]:
    """The day's symbols: TRADING_SYMBOLS, or the stock pool. With `kite` the pool is rebuilt for `day`
    (or, with TRADING_BUILDS_POOL=false, awaited); if that fails (or without `kite`, e.g. replays) the
    latest stored pool is used."""
    if settings.trading_universe == "symbols":
        if not settings.trading_symbol_list:
            raise SystemExit("Set TRADING_SYMBOLS in .env (comma-separated NSE symbols)")
        return settings.trading_symbol_list
    from app.market.pool import build_pool, latest_pool

    if not settings.trading_in_play_top:
        raise SystemExit("TRADING_UNIVERSE=liquid needs the screener on: set TRADING_IN_PLAY_TOP > 0")
    found = latest_pool(day)
    if kite is not None and (found is None or found[0] != day) and not settings.trading_builds_pool:
        found = _wait_for_pool(day)
    elif kite is not None and (found is None or found[0] != day):  # a restart reuses the day's pool
        try:
            report("building_pool")
            return build_pool(kite, day, pool_filter_from_settings())
        except Exception:  # noqa: BLE001 - fall back to the last good pool below
            log.exception("Stock pool rebuild failed; using the latest stored pool")
    if found is None or not found[1]:
        raise SystemExit("No stock pool available; run: python -m app.cli build-pool")
    if found[0] != day:
        log.warning("Using the stock pool from %s", found[0])
    return found[1]


def build_session(store: PaperStore, kind: str, day: date, replay_date: date | None = None,
                  symbols: list[str] | None = None):
    symbols = list(symbols or trading_symbols(replay_date or day))
    if settings.trading_market_symbol and settings.trading_market_symbol not in symbols:
        symbols = symbols + [settings.trading_market_symbol]  # data only; the screener never selects it
    strategy = build_strategy(settings.trading_strategy, **json.loads(settings.trading_strategy_params))
    rows = load_instruments(symbols)
    lev = mis_leverage(symbols, replay_date or day)
    instruments = {s: Instrument(s, r["id"], bool(r["intraday_short_eligible"]), lev.get(s)) for s, r in rows.items()}
    risk = RiskConfig.from_settings(allow_shorts=settings.allow_short_selling)
    costs = CostModel()
    tf = settings.trading_timeframe
    history_end = day if kind == "live_data" else day - timedelta(days=1)
    history = load_bars(symbols, tf, day - timedelta(days=settings.trading_warmup_days * 2), history_end)
    store.create_run(kind, strategy.describe(), symbols, tf, risk, replay_date,
                     share_capital_with=tuple(settings.trading_share_capital_with_list))
    in_play = in_play_from_settings() if settings.trading_in_play_top else None
    account = None  # compounding only for live trading: a replay must not size on today's live P&L
    if kind == "live_data" and settings.trading_compound_since:
        account = Account(settings.trading_account_capital_inr, tuple(settings.trading_account_strategies_list),
                          settings.trading_compound_since, settings.trading_account_sized_for_inr)
    session = PaperSession(strategy, instruments, risk, OrderManager(build_executor(costs), store), store, tf, costs,
                           history, allow_shorts=settings.allow_short_selling, in_play=in_play,
                           share_capital_with=tuple(settings.trading_share_capital_with_list),
                           pool_idle_capital=settings.trading_pool_idle_capital, account=account,
                           entry_delay_seconds=settings.trading_entry_delay_seconds)
    tokens = {int(r["instrument_token"]): s for s, r in rows.items()}
    return session, tokens


def _process(tick, session: PaperSession, store: PaperStore, b1: BarBuilder, btf: BarBuilder, source: str,
             skip_before: datetime | None = None):
    inst = session.instruments.get(tick.symbol)
    if inst is None:
        return
    day = (tick.day_open, tick.day_high, tick.day_low)
    one_min = b1.on_tick(tick.symbol, tick.price, tick.ts, tick.cum_volume, *day)
    store.save_bars(inst.instrument_id, "1m", [b for b in one_min if not _partial(b, skip_before)], source)
    for bar in btf.on_tick(tick.symbol, tick.price, tick.ts, tick.cum_volume, *day):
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
    if getattr(session.strategy, "needs_order_wins", False):
        OrderWinNews(session, store, day).load(now_ist(), at=datetime.combine(day, SESSION_OPEN, IST))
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
        PaperStore.service_status(settings.trader_name, status, {"strategy": settings.trading_strategy, **detail})
    except Exception:  # noqa: BLE001 - status reporting must never stop trading
        log.exception("Could not write trader status")


def _sleep_until(target: datetime, status: str = "sleeping", **detail) -> None:
    while not _stop_requested and now_ist() < target:
        report(status, until=target, **detail)
        systime.sleep(min(30.0, max((target - now_ist()).total_seconds(), 0.5)))
    if _stop_requested:
        raise Stop


def _catch_up(kite, session: PaperSession, day: date, last_bucket: datetime) -> bool:
    """After a mid-session start, fetch today's completed bars the live feed missed (up to and
    including `last_bucket`, the partial bucket the feed started in) and feed them to the session
    in order. Only `last_bucket` is actionable; older bars just rebuild history and state.
    Returns False while Kite hasn't published `last_bucket` for (nearly) every symbol."""
    from app.kite.historical import _Throttle, backfill_symbol

    symbols = list(session.instruments)
    picked = session.selection.get(day) if session.in_play is not None else None
    if picked is not None:
        # Today's stocks are already picked (a freeze, not a restart): only they and open positions trade today,
        # so back-fill just those, in seconds, instead of the whole pool at Kite's 3 requests/s (minutes).
        symbols = sorted(set(picked) | set(session.open) | ({session.in_play.market_symbol} - {None}))
        symbols = [s for s in symbols if s in session.instruments]
    # Ask Kite only for stocks whose bars aren't already stored: another trader running alongside stores every
    # pool stock's live bars, so a restart next to it needs almost no requests. One throttle for all of them.
    stored = load_bars(symbols, session.timeframe, day, day)
    expected = int((last_bucket - datetime.combine(day, SESSION_OPEN, IST)) / timedelta(minutes=session.minutes)) + 1
    counts = stored[stored["ts"] <= last_bucket].groupby("symbol").size() if not stored.empty else pd.Series(dtype=int)
    need = [s for s in symbols if counts.get(s, 0) < expected]
    throttle = _Throttle(settings.kite_historical_min_interval_seconds)
    for sym in need:
        try:
            backfill_symbol(kite, sym, session.timeframe, day, day, throttle=throttle)
        except LookupError as e:
            log.error("Catch-up backfill failed for %s: %s", sym, e)
    bars = load_bars(symbols, session.timeframe, day, day) if need else stored
    have = set(bars.loc[bars["ts"] == last_bucket, "symbol"]) if not bars.empty else set()
    missing = set(symbols) - have
    # A thinly traded stock can have no trade in a 5-minute bucket: don't hold selection for it.
    if len(missing) > max(2, 0.02 * len(symbols)) or missing & (set(session.open) | set(picked or ())):
        log.info("Catch-up: %s bar not yet available for %s", last_bucket.time(), sorted(missing)[:20])
        return False
    log.info("Catch-up: asked Kite for %d of %d stocks", len(need), len(symbols))
    fed = 0
    for sym in symbols:
        hist = session.history.get(sym) or []
        last_ts = hist[-1]["ts"] if hist else None
        mine = bars[(bars["symbol"] == sym) & (bars["ts"] <= last_bucket)]
        if last_ts is not None:
            mine = mine[mine["ts"] > last_ts]
        for b in mine.sort_values("ts").itertuples(index=False):
            ts = b.ts.to_pydatetime()
            session.on_bar(Bar(sym, ts, b.open, b.high, b.low, b.close, int(b.volume)), actionable=ts == last_bucket)
            fed += 1
    log.info("Catch-up complete: fed %d missed bars up to %s", fed, last_bucket.time())
    return True


def run_live_day(day: date) -> None:
    from app.kite.auth import LoginError, authenticated_client, current_session
    from app.kite.historical import backfill_symbol

    while current_session() is None:
        log.warning("No Kite session; log in at http://127.0.0.1:8000/auth/kite/login")
        _sleep_until(now_ist() + timedelta(seconds=30), "waiting_for_login")
        if now_ist().time() >= LOOP_END:
            return

    kite = authenticated_client()
    report("warming_up", universe=settings.trading_universe)
    symbols = trading_symbols(day, kite)
    # The pool build backfills its own stocks; the market index (market filter) always needs topping up.
    warm = symbols if settings.trading_universe == "symbols" else []
    if settings.trading_market_symbol:
        warm = warm + [settings.trading_market_symbol]
    for sym in warm:
        try:
            backfill_symbol(kite, sym, settings.trading_timeframe,
                            day - timedelta(days=settings.trading_warmup_days * 2), day)
        except (LookupError, LoginError) as e:
            log.error("Warm-up backfill failed for %s: %s", sym, e)

    store = PaperStore()
    session, tokens = build_session(store, "live_data", day, symbols=symbols)
    session.restore(store.live_state(day, session.strategy.key), day)
    session.prime_session(day)
    news = None
    if getattr(session.strategy, "needs_order_wins", False):
        news = OrderWinNews(session, store, day)
        news.load(now_ist())
    feed = KiteTickFeed(current_session()["access_token"], tokens)
    feed.start()
    started = now_ist()
    # Bars whose bucket began before the feed started are partial; never trade or store them.
    skip_before = started if started > datetime.combine(day, SESSION_OPEN, IST) else None
    b1, btf = BarBuilder(1), BarBuilder(session.minutes)
    open_dt = datetime.combine(day, SESSION_OPEN, IST)
    close_dt = datetime.combine(day, SESSION_CLOSE, IST)
    # Started mid-session: once the partial bucket closes, back-fill it (and anything before it that the
    # warm-up couldn't see as complete) from Kite history. Hold stock selection until then.
    catch_up_bucket = catch_up_due = None
    if skip_before is not None and skip_before < close_dt:
        catch_up_bucket = bucket_start(started, session.minutes)
        catch_up_due = catch_up_bucket + timedelta(minutes=session.minutes, seconds=10)
        session.hold_selection = True
    last_beat = last_exit_check = 0.0
    status = "running"
    last_loop = now_ist()
    try:
        while not _stop_requested:
            try:
                tick = feed.ticks.get(timeout=0.5)
            except queue.Empty:
                tick = None
            now = now_ist()
            if now.time() >= LOOP_END:
                break
            # The gap since the previous pass ended: the tick wait above, plus any host sleep. The trader's own work
            # (a minutes-long catch-up, a candle close across hundreds of stocks) is not counted: on 2026-10-28
            # counting it made every catch-up look like a freeze, which started another catch-up, all day.
            if now - last_loop > SUSPEND_GAP and open_dt <= now < close_dt:
                # The process was frozen (host sleep, VM pause): in-progress candles mix ticks from before and
                # after the gap and bars were missed. Start over exactly like a mid-session start.
                log.warning("Loop was suspended for %s; resyncing candles", now - last_loop)
                store.system_event(settings.trader_name, "suspended", "warning",
                                   f"Trader was frozen for {int((now - last_loop).total_seconds())}s "
                                   "(host asleep?); back-filling missed candles", {"since": last_loop})
                b1, btf = BarBuilder(1), BarBuilder(session.minutes)
                skip_before = now
                catch_up_bucket = bucket_start(now, session.minutes)
                catch_up_due = catch_up_bucket + timedelta(minutes=session.minutes, seconds=10)
                session.hold_selection = True
            if tick is not None and open_dt <= tick.ts < close_dt:
                _process(tick, session, store, b1, btf, "websocket", skip_before)
            now = now_ist()
            if catch_up_due is not None and now >= catch_up_due:
                giving_up = now >= catch_up_bucket + timedelta(minutes=session.minutes * 2)
                if _catch_up(kite, session, day, catch_up_bucket) or giving_up:
                    if giving_up:
                        store.system_event(settings.trader_name, "catch_up_incomplete", "warning",
                                           "Missed bars could not be back-filled; selection uses what is available", {})
                    catch_up_due = None
                    session.hold_selection = False
                else:
                    catch_up_due = now + timedelta(seconds=10)
                now = now_ist()
            if news is not None:
                news.poll(now)
            _flush(now, session, store, b1, btf, "websocket", skip_before)
            if open_dt <= now < close_dt:
                ages = [(now - t).total_seconds() for t in session.last_tick_at.values()]
                freshest = min(ages) if ages else None
                ok = feed.connected.is_set() and freshest is not None and freshest <= settings.stale_data_seconds
                if now - open_dt < timedelta(seconds=settings.stale_data_seconds):
                    ok = ok or feed.connected.is_set()  # give the feed time to deliver the first ticks
                session.set_data_ok(ok, now, {"connected": feed.connected.is_set(), "freshest_tick_age_s": freshest,
                                              "error": feed.last_error})
            if session.open and systime.monotonic() - last_exit_check >= EXIT_CHECK_SECONDS:
                last_exit_check = systime.monotonic()
                if session.manual_exits(now):
                    log.info("Closed position(s) on the user's request from the dashboard")
            if systime.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                last_beat = systime.monotonic()
                store.heartbeat(status, {**session.snapshot(now), "feed_connected": feed.connected.is_set(),
                                         "feed_error": feed.last_error, "feed_disconnects": feed.disconnects,
                                         "feed_last_disconnect_at": feed.last_disconnect_at})
                report("running", run_id=store.run_id)
            if feed.failed.is_set():
                status = "failed"
                store.system_event(settings.trader_name, "feed_failed", "critical", "Kite ticker stopped reconnecting",
                                   {})
                break
            last_loop = now_ist()
    finally:
        feed.stop()
        now = now_ist()
        _flush(now, session, store, b1, btf, "websocket", skip_before)
        final = "failed" if status == "failed" else "stopped" if _stop_requested else "completed"
        store.heartbeat(final, session.snapshot(now))
        store.finish_run(final)


def build_pool_overnight(day: date) -> None:
    """Build `day`'s stock pool ahead of the session with a still-valid Kite login. Failures only log:
    the morning start rebuilds the pool if it isn't there."""
    from app.kite.auth import LoginError, authenticated_client
    from app.market.pool import build_pool, latest_pool

    found = latest_pool(day)
    if found is not None and found[0] == day and found[1]:
        return
    try:
        kite = authenticated_client()
    except LoginError:
        log.warning("No Kite session for the overnight pool build; it will be built at %s", POOL_START)
        return
    report("building_pool", day=day)
    try:
        build_pool(kite, day, pool_filter_from_settings())
    except Exception:  # noqa: BLE001 - the morning start retries
        log.exception("Overnight stock pool build failed; it will be retried at %s", POOL_START)


def run_live_forever() -> None:
    pool_universe = settings.trading_universe != "symbols"
    start = POOL_START if pool_universe else PRE_OPEN_START
    wake = NIGHT_POOL_AT if pool_universe else start
    night_built: date | None = None
    while not _stop_requested:
        now = now_ist()
        today = now.date()
        if not is_trading_day(today) or now.time() >= LOOP_END:
            nxt = today + timedelta(days=1)
            while not is_trading_day(nxt):
                nxt += timedelta(days=1)
            log.info("Market closed; sleeping until %s %s", nxt, wake)
            _sleep_until(datetime.combine(nxt, wake, IST), "market_closed")
            continue
        if now.time() < start:
            if now.time() < wake:
                _sleep_until(datetime.combine(today, wake, IST), "market_closed")
            elif pool_universe and settings.trading_builds_pool and night_built != today:
                night_built = today
                build_pool_overnight(today)
            else:
                _sleep_until(datetime.combine(today, start, IST), "before_open")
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
