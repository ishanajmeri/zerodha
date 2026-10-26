"""Daily stock pool: the stocks the morning screen may pick from. Rebuilt before every open.

1. NSE F&O stocks, from Kite's NFO futures. NSE keeps F&O stocks out of its ASM/GSM surveillance
   frameworks and out of the trade-for-trade (BE) series, so neither needs a separate check.
2. On Zerodha's MIS list: intraday trading, including shorts, is allowed. This list also refreshes
   instruments.intraday_short_eligible for every NSE equity.
3. The screen's point-in-time checks (price band, 20-session turnover, history), from stored 5m
   candles, so the trader only subscribes to stocks that can pass them in the morning.

A second pool, 'liquid', is every MIS stock (not only F&O) passing the same checks; the breakdown
scanner (app.scanner) scans it.
"""

import logging
import re
from datetime import date, timedelta

import httpx
import numpy as np
import pandas as pd

from app.config import settings
from app.db import connect
from app.research.universe import InPlayFilter

log = logging.getLogger(__name__)

MIS_URL = "https://zerodha.com/margin-calculator/Equity/"
# NSE's Nifty Total Market constituents (~750 stocks) with their industry, for the scanner's sector score.
INDUSTRY_URL = "https://nsearchives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv"
_MIS_ROW = re.compile(r'data-scrip="([^"]+)"[^>]*?data-mis_multiplier="([\d.]+)"', re.S)


def parse_mis_page(html: str) -> dict[str, float]:
    """Zerodha's equity margin page: symbol -> MIS leverage, for every stock allowed in MIS."""
    return {sym.strip().upper(): float(lev) for sym, lev in _MIS_ROW.findall(html)}


def fetch_mis_list() -> dict[str, float]:
    resp = httpx.get(MIS_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=30, follow_redirects=True)
    resp.raise_for_status()
    mis = parse_mis_page(resp.text)
    if len(mis) < 500:
        # A changed or truncated page must not revoke intraday eligibility across the board.
        raise RuntimeError(f"Zerodha MIS list looks incomplete ({len(mis)} stocks); not applying")
    return mis


def parse_industries(csv_text: str) -> dict[str, str]:
    import csv
    import io

    return {r["Symbol"].strip().upper(): r["Industry"].strip()
            for r in csv.DictReader(io.StringIO(csv_text)) if r.get("Symbol") and r.get("Industry")}


def refresh_industries() -> int:
    """Store each NSE equity's industry from NSE's index constituents file; returns how many were set."""
    resp = httpx.get(INDUSTRY_URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=30, follow_redirects=True)
    resp.raise_for_status()
    industries = parse_industries(resp.text)
    if len(industries) < 500:
        raise RuntimeError(f"Industry list looks incomplete ({len(industries)} stocks); not applying")
    with connect() as conn:
        return conn.execute(
            """
            UPDATE instruments i SET industry = v.industry, updated_at = now()
            FROM unnest(%s::text[], %s::text[]) AS v(symbol, industry)
            WHERE i.exchange = 'NSE' AND i.tradingsymbol = v.symbol AND i.industry IS DISTINCT FROM v.industry
            """,
            (list(industries), list(industries.values())),
        ).rowcount


def fo_underlyings(nfo_rows: list[dict]) -> set[str]:
    """Underlyings with futures on NFO. Index names (NIFTY, BANKNIFTY, ...) drop out later,
    when the pool is intersected with NSE cash equities."""
    return {r["name"].strip().upper() for r in nfo_rows
            if r.get("segment") == "NFO-FUT" and r.get("instrument_type") == "FUT" and r.get("name")}


def pool_stats(bars: pd.DataFrame, day: date) -> pd.DataFrame:
    """Per symbol, as of the open of `day`: prev_close, turnover_cr (average ₹ crore traded over the
    last 20 sessions) and sessions_before. Same definitions as indicators.session_context."""
    bars = bars[bars["session_date"] < day]
    daily = (bars.assign(value=bars["close"] * bars["volume"] / 1e7)
             .groupby(["symbol", "session_date"], sort=True)
             .agg(close=("close", "last"), value=("value", "sum")))
    by_symbol = daily.groupby(level="symbol")
    return pd.DataFrame({
        "prev_close": by_symbol["close"].last(),
        "turnover_cr": by_symbol["value"].apply(lambda s: s.tail(20).mean() if len(s) >= 5 else np.nan),
        "sessions_before": by_symbol.size(),
    })


def pool_reasons(stats: dict | None, flt: InPlayFilter) -> list[str]:
    """Why a tradable stock can't pass the screen's point-in-time checks (empty = it can)."""
    if stats is None:
        return ["no_candles"]
    reasons = []
    price, turnover, sessions = stats["prev_close"], stats["turnover_cr"], stats["sessions_before"]
    if flt.min_price is not None and not price >= flt.min_price:
        reasons.append("price_below_min")
    if flt.max_price is not None and not price <= flt.max_price:
        reasons.append("price_above_max")
    if flt.min_turnover_cr is not None and not turnover >= flt.min_turnover_cr:
        reasons.append("turnover_below_min")
    if flt.min_sessions is not None and not sessions >= flt.min_sessions:
        reasons.append("short_history")
    return reasons


def refresh_mis_eligibility(kite) -> tuple[dict[str, float], set[str]]:
    """Sync the instrument master and Zerodha's MIS list, and set every NSE equity's
    intraday_short_eligible from it. Returns (MIS list, active NSE equities)."""
    from app.kite.instruments import sync_instruments

    sync_instruments(kite)
    mis = fetch_mis_list()
    with connect() as conn, conn.transaction():
        conn.execute(
            """
            UPDATE instruments SET intraday_short_eligible = (tradingsymbol = ANY(%s)),
                                   eligibility_checked_at = now(), updated_at = now()
            WHERE exchange = 'NSE' AND instrument_type = 'EQ' AND is_active
            """,
            (list(mis),),
        )
        equities = {r["tradingsymbol"] for r in conn.execute(
            "SELECT tradingsymbol FROM instruments WHERE exchange = 'NSE' AND instrument_type = 'EQ' AND is_active"
        ).fetchall()}
    return mis, equities


def build_pool(kite, day: date, flt: InPlayFilter, throttle=None) -> list[str]:
    """Rebuild and store `day`'s F&O pool; returns the selected symbols."""
    from app.kite.historical import backfill_symbol
    from app.research.data import load_bars

    mis, equities = refresh_mis_eligibility(kite)
    fo = fo_underlyings(kite.instruments("NFO")) & equities  # drops the indices
    tradable = sorted(s for s in fo if s in mis)

    start = day - timedelta(days=settings.trading_warmup_days * 2)
    for sym in tradable:
        try:
            backfill_symbol(kite, sym, settings.trading_timeframe, start, day, throttle=throttle)
        except LookupError as e:
            log.error("Pool backfill failed for %s: %s", sym, e)
    stats = pool_stats(load_bars(tradable, settings.trading_timeframe, start, day - timedelta(days=1)), day)
    return store_pool("fno", day, fo, mis, stats, flt)


def build_liquid_pool(kite, day: date, flt: InPlayFilter, throttle=None) -> list[str]:
    """Every NSE equity on the MIS list that passes `flt`'s price, turnover and history checks.
    The checks use daily candles (one request per stock); the selected stocks then get the 5m
    history the scanner needs. Returns the selected symbols."""
    from app.kite.historical import _Throttle, backfill_symbol
    from app.research.data import load_bars

    throttle = throttle or _Throttle(settings.kite_historical_min_interval_seconds)
    try:
        refresh_industries()
    except Exception:  # noqa: BLE001 - the sector score falls back to the last stored industries
        log.exception("Could not refresh industries")
    mis, equities = refresh_mis_eligibility(kite)
    tradable = sorted(s for s in equities if s in mis)
    start, prev_day = day - timedelta(days=60), day - timedelta(days=1)  # ~40 sessions of daily candles
    for sym in tradable:
        try:
            backfill_symbol(kite, sym, "1d", start, prev_day, throttle=throttle)
        except LookupError as e:
            log.error("Daily backfill failed for %s: %s", sym, e)
    stats = pool_stats(load_bars(tradable, "1d", start, prev_day), day)
    selected = store_pool("liquid", day, tradable, mis, stats, flt)
    warm_from = day - timedelta(days=settings.trading_warmup_days * 2)
    for sym in selected:
        try:
            backfill_symbol(kite, sym, "5m", warm_from, day, throttle=throttle)
        except LookupError as e:
            log.error("5m backfill failed for %s: %s", sym, e)
    return selected


def store_pool(pool: str, day: date, universe, mis: dict[str, float], stats: pd.DataFrame,
               flt: InPlayFilter) -> list[str]:
    """Write one row per stock of `universe` with why it was left out; returns the selected symbols."""
    rows = []
    for sym in sorted(universe):
        st = stats.loc[sym].to_dict() if sym in stats.index else None
        reasons = pool_reasons(st, flt) if sym in mis else ["not_on_mis_list"]
        st = st or {}
        rows.append((pool, day, sym, sym in mis, mis.get(sym), _num(st.get("prev_close")),
                     _num(st.get("turnover_cr")),
                     None if st.get("sessions_before") is None else int(st["sessions_before"]), not reasons, reasons))
    selected = [r[2] for r in rows if r[8]]
    tradable = sum(1 for r in rows if r[3])
    with connect() as conn, conn.transaction():
        conn.execute("DELETE FROM stock_pool WHERE pool = %s AND pool_date = %s", (pool, day))
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO stock_pool (pool, pool_date, symbol, tradable, mis_leverage, prev_close, turnover_cr,
                                        sessions, selected, reasons)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                rows,
            )
        conn.execute(
            """
            INSERT INTO system_events (component, event_type, message, payload)
            VALUES ('pool', 'pool_built', %s, jsonb_build_object('pool', %s::text, 'stocks', %s::int,
                                                                  'tradable', %s::int, 'selected', %s::int))
            """,
            (f"Stock pool '{pool}' for {day}: {len(selected)} of {len(rows)} stocks", pool, len(rows), tradable,
             len(selected)),
        )
    log.info("Stock pool '%s' for %s: %d of %d stocks (%d on the MIS list)", pool, day, len(selected), len(rows),
             tradable)
    return selected


def latest_pool(day: date, tradable_only: bool = False, pool: str = "fno") -> tuple[date, list[str]] | None:
    """The most recent stored pool on or before `day`: its date and symbols (selected ones, or with
    `tradable_only` every stock on the MIS list, for backtests that apply the checks themselves)."""
    column = "tradable" if tradable_only else "selected"
    with connect() as conn:
        row = conn.execute("SELECT max(pool_date) AS d FROM stock_pool WHERE pool = %s AND pool_date <= %s",
                           (pool, day)).fetchone()
        if row["d"] is None:
            return None
        syms = conn.execute(f"SELECT symbol FROM stock_pool WHERE pool = %s AND pool_date = %s AND {column} "
                            "ORDER BY symbol", (pool, row["d"])).fetchall()
    return row["d"], [r["symbol"] for r in syms]


def _num(v):
    return None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)
