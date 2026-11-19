"""Breakdown scanner process: watches every liquid MIS stock on live Kite data and records, every 5
minutes from 09:30, which ones meet the rules in app.scanner.rules. It never places or simulates orders.

    python -m app.scanner.run live        # long-running; scans each market day
    python -m app.scanner.run scan --date 2026-10-23 --at 10:15   # one scan from stored candles

Each morning at 08:30 it rebuilds the stock pool (MIS list, price band, turnover, history):
about 15 minutes of Kite history requests, done before the open.
"""

import argparse
import json
import logging
import queue
import signal
import sys
import time as systime
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from app.config import settings
from app.db import connect
from app.market.calendar import IST, SESSION_CLOSE, SESSION_OPEN, is_trading_day
from app.research.data import load_bars
from app.research.indicators import session_vwap
from app.scanner.rules import ScanRules, evaluate, rank, score
from app.trading.candles import BarBuilder, bucket_start
from app.trading.session import HISTORY_BARS
from app.trading.store import PaperStore

log = logging.getLogger("scanner")

PREP_START = time(8, 30)
LOOP_END = time(15, 31)
SCAN_DELAY = timedelta(seconds=3)  # after a 5m boundary: the bar builder emits bars 2s after their close
HEARTBEAT_SECONDS = 10
SUSPEND_GAP = timedelta(seconds=20)
TIMEFRAME = "5m"

_stop_requested = False


class Stop(Exception):
    pass


def _request_stop(*_):
    global _stop_requested
    _stop_requested = True


def now_ist() -> datetime:
    return datetime.now(IST)


def report(status: str, **detail) -> None:
    try:
        PaperStore.service_status("scanner", status, detail)
    except Exception:  # noqa: BLE001 - status reporting must never stop the scanner
        log.exception("Could not write scanner status")


def _sleep_until(target: datetime, status: str) -> None:
    while not _stop_requested and now_ist() < target:
        report(status, until=target)
        systime.sleep(min(30.0, max((target - now_ist()).total_seconds(), 0.5)))
    if _stop_requested:
        raise Stop


def day_context(hist: pd.DataFrame) -> dict | None:
    """What indicators.session_context gives the next session's bars, from earlier sessions only:
    prev_close, prev_low, turnover_cr and the normal cumulative volume at each bar index (rvol base)."""
    if hist.empty:
        return None
    sd = hist["session_date"]
    daily = hist.assign(value=hist["close"] * hist["volume"] / 1e7).groupby(sd, sort=True).agg(
        close=("close", "last"), low=("low", "min"), value=("value", "sum"))
    cum = hist["volume"].groupby(sd).cumsum()
    base = cum.groupby(hist.groupby(sd).cumcount()).apply(lambda s: s.tail(20).mean() if len(s) >= 5 else np.nan)
    return {"prev_close": daily["close"].iloc[-1], "prev_low": daily["low"].iloc[-1],
            "turnover_cr": daily["value"].tail(20).mean() if len(daily) >= 5 else np.nan, "rvol_base": base}


def today_features(today: pd.DataFrame, ctx: dict) -> pd.DataFrame:
    """The columns rules.evaluate needs, for one symbol's bars of the current session."""
    out = today.reset_index(drop=True).copy()
    out["bar_index"] = np.arange(len(out))
    out["vwap"] = session_vwap(out)
    out["rvol"] = out["volume"].cumsum() / out["bar_index"].map(ctx["rvol_base"]).replace(0, np.nan)
    for k in ("prev_close", "prev_low", "turnover_cr"):
        out[k] = ctx[k]
    return out


class Scanner:
    """Per-symbol 5m history (stored candles + live bars) and the scan over it."""

    def __init__(self, rules: ScanRules, history: pd.DataFrame, industries: dict[str, str] | None = None,
                 market_symbol: str | None = None):
        self.rules = rules
        self.industries = industries or {}
        self.market_symbol = market_symbol
        self.history: dict[str, list[dict]] = {}
        self.quotes: dict[str, tuple[float | None, float | None]] = {}
        self.last_tick_at: dict[str, datetime] = {}
        self._context: dict[tuple[str, date], dict | None] = {}
        self.merge(history)

    def merge(self, bars: pd.DataFrame) -> None:
        """Add stored candles; they replace live bars with the same start time."""
        cols = ["ts", "session_date", "open", "high", "low", "close", "volume"]
        for sym, g in bars.groupby("symbol"):
            by_ts = {r["ts"]: r for r in self.history.get(sym, [])}
            for r in g[cols].to_dict("records"):
                r["ts"] = r["ts"].to_pydatetime() if hasattr(r["ts"], "to_pydatetime") else r["ts"]
                by_ts[r["ts"]] = r
            self.history[sym] = [by_ts[k] for k in sorted(by_ts)][-HISTORY_BARS:]

    def on_bar(self, bar) -> None:
        rows = self.history.setdefault(bar.symbol, [])
        if rows and rows[-1]["ts"] >= bar.ts:
            return
        rows.append({"ts": bar.ts, "session_date": bar.ts.date(), "open": bar.open, "high": bar.high,
                     "low": bar.low, "close": bar.close, "volume": bar.volume})
        del rows[:-HISTORY_BARS]

    def spreads(self) -> dict[str, float]:
        out = {}
        for sym, (bid, ask) in self.quotes.items():
            if bid and ask and ask >= bid:
                out[sym] = (ask - bid) / ((ask + bid) / 2) * 100
        return out

    def _split(self, sym: str, day: date) -> tuple[pd.DataFrame, dict | None]:
        frame = pd.DataFrame(self.history[sym])
        today = frame[frame["session_date"] == day]
        key = (sym, day)
        if key not in self._context:  # history before today doesn't change during the day
            self._context[key] = day_context(frame[frame["session_date"] < day])
        return today, self._context[key]

    def market_change(self, bar_ts: datetime) -> float | None:
        rows = self.history.get(self.market_symbol or "")
        if not rows or rows[-1]["ts"] != bar_ts:
            return None
        today, ctx = self._split(self.market_symbol, bar_ts.date())
        return None if ctx is None else (today["close"].iloc[-1] / ctx["prev_close"] - 1) * 100

    def scan(self, scan_at: datetime) -> pd.DataFrame:
        """Score the candle that closed at `scan_at` for every symbol that has it."""
        bar_ts = scan_at - timedelta(minutes=self.rules.timeframe_minutes)
        spreads = self.spreads()
        found = []
        for sym, rows in self.history.items():
            if not rows or rows[-1]["ts"] != bar_ts or sym == self.market_symbol:
                continue
            today, ctx = self._split(sym, bar_ts.date())
            if ctx is None:
                continue
            res = evaluate(today_features(today.assign(symbol=sym), ctx), self.rules, spreads=spreads)
            found.append(res[res["scan_at"] == scan_at])
        if not found:
            return pd.DataFrame()
        results = pd.concat(found, ignore_index=True)
        mkt = self.market_change(bar_ts)
        return rank(score(results, self.rules, {pd.Timestamp(scan_at): mkt} if mkt is not None else None,
                          self.industries))


def load_industries(symbols: list[str]) -> dict[str, str]:
    with connect() as conn:
        rows = conn.execute("SELECT tradingsymbol, industry FROM instruments WHERE exchange = 'NSE' "
                            "AND tradingsymbol = ANY(%s) AND industry IS NOT NULL", (symbols,)).fetchall()
    return {r["tradingsymbol"]: r["industry"] for r in rows}


def save_results(results: pd.DataFrame) -> None:
    if results.empty:
        return
    cols = ["scan_at", "symbol", "session_date", "passed", "fresh", "price", "prev_close", "vwap", "rvol",
            "or_high", "or_low", "spread_pct", "stop", "target", "reward_risk", "score", "industry",
            "sector_chg_pct", "market_chg_pct", "turnover_cr", "qty"]
    rows = []
    for r in results.to_dict("records"):
        vals = [None if not isinstance(r[c], (str, bool)) and pd.isna(r[c]) else r[c] for c in cols]
        vals[0] = r["scan_at"].to_pydatetime() if hasattr(r["scan_at"], "to_pydatetime") else r["scan_at"]
        vals = [v.item() if isinstance(v, np.generic) else v for v in vals]
        rows.append((*vals, json.dumps(r["checks"]), json.dumps(r["points"])))
    with connect() as conn, conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            f"""
            INSERT INTO scanner_results ({", ".join(cols)}, checks, points)
            VALUES ({", ".join(["%s"] * (len(cols) + 2))})
            ON CONFLICT (scan_at, symbol) DO UPDATE SET
                passed = EXCLUDED.passed, fresh = EXCLUDED.fresh, price = EXCLUDED.price,
                prev_close = EXCLUDED.prev_close, vwap = EXCLUDED.vwap, rvol = EXCLUDED.rvol,
                or_high = EXCLUDED.or_high, or_low = EXCLUDED.or_low, spread_pct = EXCLUDED.spread_pct,
                stop = EXCLUDED.stop, target = EXCLUDED.target, reward_risk = EXCLUDED.reward_risk,
                score = EXCLUDED.score, industry = EXCLUDED.industry, sector_chg_pct = EXCLUDED.sector_chg_pct,
                market_chg_pct = EXCLUDED.market_chg_pct, turnover_cr = EXCLUDED.turnover_cr, qty = EXCLUDED.qty,
                checks = EXCLUDED.checks, points = EXCLUDED.points
            """,
            rows,
        )


def scan_times(day: date, minutes: int, opening_range_minutes: int) -> list[datetime]:
    """09:30, 09:35, ... 15:30: every candle close once the opening range is complete."""
    first = datetime.combine(day, SESSION_OPEN, IST) + timedelta(minutes=opening_range_minutes)
    close = datetime.combine(day, SESSION_CLOSE, IST)
    out, t = [], first
    while t <= close:
        out.append(t)
        t += timedelta(minutes=minutes)
    return out


def _pool(kite, day: date) -> list[str]:
    from app.market.pool import build_pool, latest_pool
    from app.trading.run import pool_filter_from_settings

    found = latest_pool(day)
    if found is not None and found[0] == day and found[1]:
        return found[1]  # a restart reuses the day's pool
    report("building_pool")
    try:
        return build_pool(kite, day, pool_filter_from_settings())
    except Exception:  # noqa: BLE001 - fall back to the last good pool
        log.exception("Stock pool rebuild failed; using the latest stored pool")
        if found is None or not found[1]:
            raise
        return found[1]


def _catch_up(kite, scanner: Scanner, symbols: list[str], day: date) -> None:
    """Back-fill today's completed candles from Kite (after a mid-session start or a freeze)."""
    from app.kite.historical import _Throttle, backfill_symbol

    throttle = _Throttle(settings.kite_historical_min_interval_seconds)
    for sym in symbols:
        try:
            backfill_symbol(kite, sym, TIMEFRAME, day, day, throttle=throttle)
        except LookupError as e:
            log.error("Catch-up backfill failed for %s: %s", sym, e)
    scanner.merge(load_bars(symbols, TIMEFRAME, day, day))


def run_live_day(day: date) -> None:
    from app.kite.auth import authenticated_client, current_session
    from app.trading.feeds import KiteTickFeed
    from app.trading.run import load_instruments

    while current_session() is None:
        log.warning("No Kite session; log in at http://127.0.0.1:8000/auth/kite/login")
        _sleep_until(now_ist() + timedelta(seconds=30), "waiting_for_login")
        if now_ist().time() >= LOOP_END:
            return
    kite = authenticated_client()
    symbols = _pool(kite, day)
    rules = ScanRules.from_settings()
    market = settings.trading_market_symbol
    watched = symbols + [market] if market and market not in symbols else symbols  # the market: data only
    rows = load_instruments(watched)
    tokens = {int(r["instrument_token"]): s for s, r in rows.items()}
    scanner = Scanner(rules, load_bars(watched, TIMEFRAME, day - timedelta(days=settings.trading_warmup_days * 2), day),
                      load_industries(symbols), market)
    log.info("Scanning %d liquid stocks", len(symbols))

    open_dt = datetime.combine(day, SESSION_OPEN, IST)
    close_dt = datetime.combine(day, SESSION_CLOSE, IST)
    feed = KiteTickFeed(current_session()["access_token"], tokens)
    feed.start()
    started = now_ist()
    skip_before = started if started > open_dt else None
    builder = BarBuilder(rules.timeframe_minutes)
    # Started (or frozen) mid-session: once the partial bucket has closed and Kite has published it,
    # back-fill everything missed so far.
    catch_up_due = bucket_start(started, rules.timeframe_minutes) + timedelta(minutes=rules.timeframe_minutes,
                                                                             seconds=60) if skip_before else None
    pending = [t for t in scan_times(day, rules.timeframe_minutes, rules.opening_range_minutes) if t > started]
    last_beat, last_loop, last_scan = 0.0, started, None
    try:
        while not _stop_requested:
            now = now_ist()
            if now.time() >= LOOP_END:
                break
            if now - last_loop > SUSPEND_GAP and open_dt <= now < close_dt:
                log.warning("Loop was suspended for %s; resyncing candles", now - last_loop)
                builder, skip_before = BarBuilder(rules.timeframe_minutes), now
                catch_up_due = bucket_start(now, rules.timeframe_minutes) + timedelta(
                    minutes=rules.timeframe_minutes, seconds=60)
                pending = [t for t in pending if t > now]  # scans missed while frozen are skipped
            last_loop = now
            try:
                tick = feed.ticks.get(timeout=0.5)
                if open_dt <= tick.ts < close_dt:
                    scanner.quotes[tick.symbol] = (tick.bid, tick.ask)
                    scanner.last_tick_at[tick.symbol] = tick.ts
                    for bar in builder.on_tick(tick.symbol, tick.price, tick.ts, tick.cum_volume, tick.day_open,
                                               tick.day_high, tick.day_low):
                        if skip_before is None or bar.ts >= skip_before:
                            scanner.on_bar(bar)
            except queue.Empty:
                pass
            now = now_ist()
            for bar in builder.flush(now):
                if skip_before is None or bar.ts >= skip_before:
                    scanner.on_bar(bar)
            if catch_up_due is not None and now >= catch_up_due:
                _catch_up(kite, scanner, watched, day)
                catch_up_due = None
                now = last_loop = now_ist()  # the back-fill takes minutes; that isn't a freeze
            if pending and now >= pending[0] + SCAN_DELAY:
                scan_at = pending.pop(0)
                t0 = systime.monotonic()
                results = scanner.scan(scan_at)
                save_results(results)
                hits = int(results["passed"].sum()) if not results.empty else 0
                last_scan = {"at": scan_at, "stocks": len(results), "hits": hits,
                             "seconds": round(systime.monotonic() - t0, 1)}
                log.info("Scan %s: %d hits of %d stocks (%.1fs)", scan_at.time(), hits, len(results),
                         last_scan["seconds"])
                now = last_loop = now_ist()  # a long scan isn't a freeze either
            if systime.monotonic() - last_beat >= HEARTBEAT_SECONDS:
                last_beat = systime.monotonic()
                ages = [(now - t).total_seconds() for t in scanner.last_tick_at.values()]
                report("running", stocks=len(symbols), last_scan=last_scan, next_scan=pending[0] if pending else None,
                       feed_connected=feed.connected.is_set(), feed_error=feed.last_error,
                       freshest_tick_age_s=min(ages) if ages else None)
            if feed.failed.is_set():
                report("failed", error="Kite ticker stopped reconnecting")
                break
    finally:
        feed.stop()


def run_live_forever() -> None:
    while not _stop_requested:
        now = now_ist()
        today = now.date()
        if not is_trading_day(today) or now.time() >= LOOP_END:
            nxt = today + timedelta(days=1)
            while not is_trading_day(nxt):
                nxt += timedelta(days=1)
            log.info("Market closed; sleeping until %s %s", nxt, PREP_START)
            _sleep_until(datetime.combine(nxt, PREP_START, IST), "market_closed")
            continue
        if now.time() < PREP_START:
            _sleep_until(datetime.combine(today, PREP_START, IST), "before_open")
            continue
        log.info("Starting the scanner for %s", today)
        run_live_day(today)
        report("completed")


def scan_stored(day: date, at: time, symbols: list[str] | None = None) -> pd.DataFrame:
    """One scan from stored candles, as the live scanner would have run it at `at` on `day`."""
    from app.market.pool import latest_pool

    if symbols is None:
        found = latest_pool(day)
        if found is None:
            raise SystemExit("No stock pool stored; run: python -m app.cli build-pool")
        symbols = found[1]
    rules = ScanRules.from_settings()
    scan_at = datetime.combine(day, at, IST)
    market = settings.trading_market_symbol
    bars = load_bars(symbols + ([market] if market else []), TIMEFRAME,
                     day - timedelta(days=settings.trading_warmup_days * 2), day)
    bars = bars[bars["ts"] < scan_at]
    return Scanner(rules, bars, load_industries(symbols), market).scan(scan_at)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="app.scanner.run")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("live", help="scan live Kite data every 5 minutes from 09:30")
    sc = sub.add_parser("scan", help="run one scan from stored candles and print the hits")
    sc.add_argument("--date", type=date.fromisoformat, required=True)
    sc.add_argument("--at", type=time.fromisoformat, required=True, help="scan time, e.g. 10:15")
    sc.add_argument("--symbols", help="comma-separated; defaults to the stored stock pool")
    sc.add_argument("--save", action="store_true", help="store the results like a live scan")
    args = parser.parse_args(argv)
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    from app.migrate import run_migrations

    run_migrations()
    if args.command == "scan":
        syms = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None
        res = scan_stored(args.date, args.at, syms)
        if args.save:
            save_results(res)
        if res.empty:
            print("No stock has a candle closing at that time")
            return
        hits = res[res["passed"]]
        print(f"{len(hits)} hits of {len(res)} stocks")
        cols = ["symbol", "score", "price", "chg_pct", "rvol", "or_low", "stop", "target", "reward_risk", "qty", "fresh"]
        print((hits if len(hits) else res.head(10))[cols].round(2).to_string(index=False))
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
