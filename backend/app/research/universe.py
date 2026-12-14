"""Daily "stocks in play" selection.

Once the first `select_bar` bars of a session have closed, rank every symbol by how
unusual its opening is (relative volume, gap) and let only the top N trade that day.
Shared by the backtester and the paper session so both pick the same stocks.
"""

from dataclasses import asdict, dataclass
from datetime import date

import numpy as np
import pandas as pd

from app.research.indicators import breakout_follow_through, noise_strength


@dataclass(frozen=True)
class InPlayFilter:
    top_n: int = 5
    select_bar: int = 1  # selection is made when this many bars of the session have closed
    min_rvol: float = 1.5
    min_abs_gap_pct: float = 0.0
    # Larger "gaps" in a large cap are almost always splits/bonuses/demergers in unadjusted data.
    max_abs_gap_pct: float = 12.0
    # "rvol" | "gap" | "rvol_x_gap" | "drift" (most negative intraday drift first) |
    # "noise" (furthest outside its noise-area band, in sigmas; only stocks outside it qualify)
    rank_by: str = "rvol"
    # Only stocks whose recent intraday drift is at or below this (e.g. -0.10 = falling 0.10%/day in market hours).
    max_drift_pct: float | None = None
    # Skip stocks that opened below this signed gap (e.g. -0.5 drops gap-downs worse than -0.5%).
    min_signed_gap_pct: float | None = None
    # Skip the whole day when the market opened above this gap, e.g. 0.0 = trade only when the market opened down.
    # The market is `market_symbol` (e.g. "NIFTY 50") when given, otherwise the median gap of the candidates.
    max_market_gap_pct: float | None = None
    # ...and when it opened below this, e.g. -0.5 = skip big gap-down days (the market tends to bounce back).
    min_market_gap_pct: float | None = None
    market_symbol: str | None = None
    # Skip the whole day unless the market, at the selection bar's close, is at or below this % from its open
    # (e.g. 0.0 = only when it is trading below its open then: a weak market for a later drift_short entry).
    max_market_day_return_pct: float | None = None
    # Skip stocks whose average daily traded value over the last 20 sessions is below this (₹ crore).
    min_turnover_cr: float | None = None
    # Skip stocks whose previous close is outside this band (₹), and stocks with too little history.
    min_price: float | None = None
    max_price: float | None = None
    min_sessions: int | None = None
    # Never select these (e.g. index ETFs such as NIFTYBEES, which sit in the liquid pool).
    exclude_symbols: tuple[str, ...] = ()
    # rank_by="noise" only: skip breakouts less than min_noise_strength sigmas beyond their band, those closing
    # less than min_vwap_ext_pct beyond VWAP in their direction, and those whose day didn't open more than
    # min_trend_gap_pct beyond the previous close in their direction.
    min_noise_strength: float | None = None
    min_vwap_ext_pct: float | None = None
    min_trend_gap_pct: float | None = None
    # Skip stocks closing more than this % above VWAP (drift_short: already bouncing).
    max_vwap_ext_pct: float | None = None
    # Intraday leaders (momentum_long): close vs the day's open (%) within these bounds, at least this far up the
    # day's range so far (0 = at the low, 1 = at the high), and at least this % above VWAP.
    min_day_return_pct: float | None = None
    max_day_return_pct: float | None = None
    min_range_pos: float | None = None
    min_close_vwap_pct: float | None = None
    # Skip stocks closing more than this % above the previous close (drift_short: already rallying).
    max_change_pct: float | None = None
    # Skip stocks whose selection bar is not red (close not below its open), so the slot goes to the next-ranked
    # stock that is still falling into the entry (drift_late: True).
    require_red_bar: bool = False
    # order_fade: only these stocks (the ones that announced an order win since the last close) may be picked;
    # an empty list means none. None = no such check. Set by the trader each day, not from the settings.
    news_symbols: tuple[str, ...] | None = None

    def describe(self) -> dict:
        return asdict(self)


def stock_checks(rows: pd.DataFrame, flt: InPlayFilter) -> dict[str, pd.Series]:
    """Each per-stock filter, labelled, as a pass/fail Series over `rows`."""
    gap = rows["gap_pct"].abs()
    checks = {f"|gap| {flt.min_abs_gap_pct:g}-{flt.max_abs_gap_pct:g}%":
              (gap >= flt.min_abs_gap_pct) & (gap <= flt.max_abs_gap_pct)}
    if flt.min_rvol:
        checks[f"rvol ≥ {flt.min_rvol:g}"] = rows["rvol"] >= flt.min_rvol
    if flt.max_drift_pct is not None:
        checks[f"drift ≤ {flt.max_drift_pct:g}%/day"] = rows["drift_pct"] <= flt.max_drift_pct
    if flt.min_signed_gap_pct is not None:
        checks[f"gap ≥ {flt.min_signed_gap_pct:g}%"] = rows["gap_pct"] >= flt.min_signed_gap_pct
    if flt.min_turnover_cr is not None:
        checks[f"turnover ≥ ₹{flt.min_turnover_cr:g}cr"] = rows["turnover_cr"] >= flt.min_turnover_cr
    if flt.min_price is not None:
        checks[f"price ≥ ₹{flt.min_price:g}"] = rows["prev_close"] >= flt.min_price
    if flt.max_price is not None:
        checks[f"price ≤ ₹{flt.max_price:g}"] = rows["prev_close"] <= flt.max_price
    if flt.min_sessions is not None:
        checks[f"≥ {flt.min_sessions} sessions of history"] = rows["sessions_before"] >= flt.min_sessions
    if flt.news_symbols is not None:
        checks["order win announced overnight"] = rows["symbol"].isin(flt.news_symbols)
    if flt.exclude_symbols:
        checks["not excluded"] = ~rows["symbol"].isin(flt.exclude_symbols)
    day_ret = (rows["close"] / rows["day_open"] - 1) * 100
    if flt.min_day_return_pct is not None:
        checks[f"day return ≥ {flt.min_day_return_pct:g}%"] = day_ret >= flt.min_day_return_pct
    if flt.max_day_return_pct is not None:
        checks[f"day return ≤ {flt.max_day_return_pct:g}%"] = day_ret <= flt.max_day_return_pct
    if flt.min_range_pos is not None:
        span = rows["day_high"] - rows["day_low"]
        checks[f"in the top {1 - flt.min_range_pos:g} of the day's range"] = \
            (span > 0) & ((rows["close"] - rows["day_low"]) / span >= flt.min_range_pos)
    if flt.min_close_vwap_pct is not None:
        checks[f"> {flt.min_close_vwap_pct:g}% above VWAP"] = \
            (rows["close"] / rows["vwap"] - 1) * 100 > flt.min_close_vwap_pct
    if flt.max_vwap_ext_pct is not None:
        checks[f"≤ {flt.max_vwap_ext_pct:g}% from VWAP"] = (rows["close"] / rows["vwap"] - 1) * 100 <= flt.max_vwap_ext_pct
    if flt.max_change_pct is not None:
        checks[f"≤ {flt.max_change_pct:g}% above the previous close"] = \
            (rows["close"] / rows["prev_close"] - 1) * 100 <= flt.max_change_pct
    if flt.require_red_bar:
        checks["selection bar red (close < open)"] = rows["close"] < rows["open"]
    if flt.rank_by == "noise" and (flt.min_noise_strength is not None or flt.min_vwap_ext_pct is not None
                                   or flt.min_trend_gap_pct is not None):
        side, strength = noise_strength(rows["close"], rows["day_open"], rows["prev_close"], rows["noise_sigma"])
        if flt.min_noise_strength is not None:
            checks[f"≥ {flt.min_noise_strength:g} sigmas beyond the band"] = strength >= flt.min_noise_strength
        ext, trend_gap = breakout_follow_through(rows["close"], rows["vwap"], rows["gap_pct"], side)
        if flt.min_vwap_ext_pct is not None:
            checks[f"≥ {flt.min_vwap_ext_pct:g}% beyond VWAP"] = ext >= flt.min_vwap_ext_pct
        if flt.min_trend_gap_pct is not None:
            checks[f"gap > {flt.min_trend_gap_pct:g}% with the breakout"] = trend_gap > flt.min_trend_gap_pct
    return checks


def score_rows(rows: pd.DataFrame, flt: InPlayFilter) -> pd.Series:
    ok = pd.Series(True, index=rows.index)
    for passed in stock_checks(rows, flt).values():
        ok &= passed
    gap = rows["gap_pct"].abs()
    if flt.rank_by == "drift":
        score = -rows["drift_pct"]  # higher score = falls more during market hours
    elif flt.rank_by == "noise":
        score = noise_strength(rows["close"], rows["day_open"], rows["prev_close"], rows["noise_sigma"])[1]
    else:
        score = {"rvol": rows["rvol"], "gap": gap, "rvol_x_gap": rows["rvol"] * gap}[flt.rank_by]
    return score.where(ok & np.isfinite(score))


def market_gap(rows: pd.DataFrame, flt: InPlayFilter) -> pd.Series:
    """Per row: its session's market gap %, from `market_symbol` or else the median gap; NaN without data."""
    if flt.market_symbol:
        idx = rows[rows["symbol"] == flt.market_symbol].set_index("session_date")["gap_pct"]
        return rows["session_date"].map(idx)
    return rows.groupby("session_date")["gap_pct"].transform("median")


def market_day_return(rows: pd.DataFrame, flt: InPlayFilter) -> pd.Series:
    """Per row: its session's market move from the open to the selection bar's close, %, from `market_symbol`
    or else the median stock; NaN without data."""
    ret = (rows["close"] / rows["day_open"] - 1) * 100
    if flt.market_symbol:
        idx = ret[rows["symbol"] == flt.market_symbol].groupby(rows["session_date"]).first()
        return rows["session_date"].map(idx)
    return ret.groupby(rows["session_date"]).transform("median")


def market_gap_ok(rows: pd.DataFrame, flt: InPlayFilter) -> pd.Series:
    """Per row: does its session pass the market filters? rows: one selection-bar row per symbol and session."""
    ok = pd.Series(True, index=rows.index)
    if flt.max_market_gap_pct is not None or flt.min_market_gap_pct is not None:
        gap = market_gap(rows, flt)  # NaN (no market data) fails the filter
        ok &= gap.notna()
        if flt.max_market_gap_pct is not None:
            ok &= gap <= flt.max_market_gap_pct
        if flt.min_market_gap_pct is not None:
            ok &= gap >= flt.min_market_gap_pct
    if flt.max_market_day_return_pct is not None:
        ret = market_day_return(rows, flt)
        ok &= ret.notna() & (ret <= flt.max_market_day_return_pct)
    return ok


def candidates(rows: pd.DataFrame, flt: InPlayFilter) -> pd.Series:
    """Score for each tradable row; NaN where it can't be selected (the market index is never a candidate)."""
    score = score_rows(rows, flt).where(market_gap_ok(rows, flt))
    if flt.market_symbol:
        score = score.where(rows["symbol"] != flt.market_symbol)
    return score


def symbol_checks(rows: pd.DataFrame, flt: InPlayFilter, symbols) -> dict[str, dict]:
    """For each of `symbols` with a row: its gap, rvol and close, and the labels of the per-stock filters it failed
    (empty = passed them all). For the dashboard, e.g. why none of order_fade's order-win stocks was picked."""
    sub = rows[rows["symbol"].isin(list(symbols))]
    if sub.empty:
        return {}
    checks = stock_checks(sub, flt)

    def num(v):
        return None if pd.isna(v) else round(float(v), 2)

    return {r.symbol: {"gap_pct": num(r.gap_pct), "rvol": num(r.rvol), "close": num(r.close),
                       "failed": [label for label, passed in checks.items() if not bool(passed.loc[i])]}
            for i, r in zip(sub.index, sub.itertuples())}


def no_pick_reason(rows: pd.DataFrame, flt: InPlayFilter) -> str:
    """Why `candidates` picked nothing from one session's selection-bar rows, in words."""
    stocks = rows[rows["symbol"] != flt.market_symbol] if flt.market_symbol else rows
    if stocks.empty:
        return "no stock had a bar at the selection time"
    if not market_gap_ok(rows, flt).any():
        if flt.max_market_day_return_pct is not None:
            name = flt.market_symbol or "the market (median stock)"
            ret = market_day_return(rows, flt).iloc[0]
            if pd.isna(ret):
                return f"no {name} data for the market filter"
            if ret > flt.max_market_day_return_pct:
                return (f"{name} is {ret:+.2f}% from its open; this strategy needs it at or below "
                        f"{flt.max_market_day_return_pct:+.2f}%")
        name = flt.market_symbol or "the market (median stock gap)"
        gap = market_gap(rows, flt).iloc[0]
        if pd.isna(gap):
            return f"no {name} data for the market-gap filter"
        bounds = [f"≥ {flt.min_market_gap_pct:+.2f}%"] if flt.min_market_gap_pct is not None else []
        bounds += [f"≤ {flt.max_market_gap_pct:+.2f}%"] if flt.max_market_gap_pct is not None else []
        return f"{name} opened {gap:+.2f}%; this strategy needs a market gap {' and '.join(bounds)}"
    checks = stock_checks(stocks, flt)
    passed_all = pd.Series(True, index=stocks.index)
    for passed in checks.values():
        passed_all &= passed
    if passed_all.any():
        return f"{int(passed_all.sum())} of {len(stocks)} stocks passed the filters but none ranked ({flt.rank_by})"
    # the tightest filters first: they are the reason nothing qualified
    counts = sorted(((int(p.sum()), label) for label, p in checks.items()))
    detail = ", ".join(f"{label}: {n} pass" for n, label in counts[:3])
    return f"no stock passed every filter ({len(stocks)} checked; {detail})"


def select_in_play(frame: pd.DataFrame, flt: InPlayFilter) -> dict[date, list[str]]:
    """frame: prepared bars for many symbols (needs bar_index, rvol, gap_pct)."""
    rows = frame[frame["bar_index"] == flt.select_bar - 1].copy()
    rows["score"] = candidates(rows, flt)
    rows = rows.dropna(subset=["score"]).sort_values(["session_date", "score"], ascending=[True, False])
    top = rows.groupby("session_date").head(flt.top_n)
    return {d: list(g["symbol"]) for d, g in top.groupby("session_date")}


def restrict_to_selection(frame: pd.DataFrame, selection: dict[date, list[str]]) -> pd.DataFrame:
    """Keep only the bars of (symbol, session) pairs that were selected."""
    if not selection:
        return frame.iloc[0:0]
    keys = pd.DataFrame([(d, s) for d, syms in selection.items() for s in syms], columns=["session_date", "symbol"])
    return frame.merge(keys, on=["session_date", "symbol"], how="inner").sort_values(
        ["ts", "symbol"], kind="stable").reset_index(drop=True)
