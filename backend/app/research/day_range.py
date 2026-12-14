"""Day-high / day-low range estimate from ~1 year of 5-minute candles.

Used by the day-high-range Claude skill (.claude/skills/day-high-range) and by the dashboard's Positions page,
which shows the P50 for each open position as of its entry. Candle frames need columns ts, day, minute (minutes
since midnight, IST), open, high, low, close; see `frame()`.

Method: for every past day, the rise after the same time of day ("up-move" = max high after t / price at t - 1),
divided by that day's volatility unit (14-day avg range^0.2 x that morning's range^0.8), then scaled to today's.
Percentiles give the range; the share of past up-moves that would clear today's high so far gives the chance of
a new high. Tested 2026-12-14: calibrated on 174 random stock-days and 318 momentum_long days (2025 and 2026);
as a trade filter, early exit or profit target it lost money for all five traders. Treat it as a description.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

OPEN_MIN = 9 * 60 + 15   # 09:15
CLOSE_MIN = 15 * 60 + 30  # 15:30
PCTS = [25, 50, 75, 90, 95]
TOUCH_LEVELS = [0.5, 1.0, 1.5, 2.0, 3.0, 5.0]


def frame(bars: pd.DataFrame) -> pd.DataFrame:
    """Normalise bars with a `ts` column (e.g. from app.research.data.load_bars) to the shape used here."""
    if bars.empty:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "day", "minute"])
    ts = pd.to_datetime(bars["ts"])
    if getattr(ts.dt, "tz", None) is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    out = pd.DataFrame({"ts": ts.values, **{c: bars[c].astype(float).values for c in ("open", "high", "low", "close")}})
    out = out.sort_values("ts").drop_duplicates("ts")
    out["day"] = out["ts"].dt.date
    out["minute"] = out["ts"].dt.hour * 60 + out["ts"].dt.minute
    return out[(out["minute"] >= OPEN_MIN) & (out["minute"] < CLOSE_MIN)].reset_index(drop=True)


def daily_table(c: pd.DataFrame) -> pd.DataFrame:
    g = c.groupby("day")
    d = pd.DataFrame({
        "open": g["open"].first(),
        "high": g["high"].max(),
        "low": g["low"].min(),
        "close": g["close"].last(),
        "n": g.size(),
    })
    d["prev_close"] = d["close"].shift(1)
    tr = pd.concat([
        d["high"] - d["low"],
        (d["high"] - d["prev_close"]).abs(),
        (d["low"] - d["prev_close"]).abs(),
    ], axis=1).max(axis=1)
    d["tr_pct"] = tr / d["prev_close"] * 100
    # volatility known BEFORE the day starts: mean of the previous 14 days
    d["atr_pct"] = d["tr_pct"].rolling(14, min_periods=10).mean().shift(1)
    d["gap_pct"] = (d["open"] / d["prev_close"] - 1) * 100
    return d


def upmove_at(c: pd.DataFrame, cutoff: int) -> pd.DataFrame:
    """Per day: price at cutoff, high so far, and % rise after cutoff."""
    rows = []
    for day, g in c.groupby("day"):
        before = g[g["minute"] < cutoff]
        after = g[g["minute"] >= cutoff]
        if cutoff <= OPEN_MIN or before.empty:
            price = g["open"].iloc[0]
            hsf = price
            rest = g
        else:
            price = before["close"].iloc[-1]
            hsf = before["high"].max()
            rest = after
        rem_high = rest["high"].max() if not rest.empty else price
        o = g["open"].iloc[0]
        mr = (before["high"].max() - before["low"].min()) / o * 100 if not before.empty and cutoff > OPEN_MIN else np.nan
        rows.append({"day": day, "price_t": price, "hsf": hsf, "mr_pct": mr,
                     "uo_pct": (price / o - 1) * 100,
                     "up_pct": max(rem_high / price - 1, 0) * 100})
    return pd.DataFrame(rows).set_index("day")


def band(z: np.ndarray, atr: float, price: float, hsf: float) -> dict:
    out = {}
    for p in PCTS:
        move = float(np.percentile(z, p)) * atr
        out[f"P{p}"] = max(hsf, price * (1 + move / 100))
    return out


def mode_weight(mode: str) -> float:
    """Weight of today's morning range vs the 14-day range (0 = atr only)."""
    return {"atr": 0.0, "blend": 0.5, "morning": 1.0}.get(mode, None) if not mode.startswith("w") else float(mode[1:])


def scale_of(u: pd.DataFrame, mode: str) -> pd.Series:
    """Per-day volatility unit used to normalise up-moves."""
    if mode == "atr" or u["mr_pct"].isna().all():
        return u["atr_pct"]
    mr = np.maximum(u["mr_pct"], 0.25 * u["atr_pct"])
    w = mode_weight(mode)
    return u["atr_pct"] ** (1 - w) * mr ** w


def estimate(hist: pd.DataFrame, today_c: pd.DataFrame, price: float, cutoff: int, *,
             symbol: str = "", time_label: str = "open", prev_close_in: float | None = None,
             open_in: float | None = None, hsf_in: float | None = None,
             upper_band: float | None = None, check_days: int = 60, mode: str = "w0.8",
             rounded: bool = True, return_moves: bool = False) -> dict:
    if cutoff <= OPEN_MIN or today_c[today_c["minute"] < cutoff].empty:
        mode = "atr"  # no morning candles today -> nothing to measure the morning range on
    d = daily_table(hist)
    u = upmove_at(hist, cutoff).join(d[["atr_pct", "gap_pct"]])
    u = u.dropna(subset=["atr_pct", "gap_pct"])
    u["scale"] = scale_of(u, mode)
    u = u.dropna(subset=["scale"])
    u["z"] = u["up_pct"] / u["scale"]

    # today's numbers
    prev_close = prev_close_in or float(d["close"].iloc[-1])
    atr_today = float(d["tr_pct"].tail(14).mean())
    today_before = today_c[today_c["minute"] < cutoff]
    today_open = open_in or (float(today_c["open"].iloc[0]) if not today_c.empty else None)
    hsf = hsf_in or (float(today_before["high"].max()) if not today_before.empty else None)
    hsf = max(hsf or price, price)
    gap = (today_open / prev_close - 1) * 100 if today_open else None
    if mode != "atr" and not today_before.empty and cutoff > OPEN_MIN:
        mr_today = (today_before["high"].max() - today_before["low"].min()) / today_c["open"].iloc[0] * 100
        mr_today = max(mr_today, 0.25 * atr_today)
        w = mode_weight(mode)
        scale_today = float(atr_today ** (1 - w) * mr_today ** w)
    else:
        scale_today = atr_today

    z_all = u["z"].values
    res = {
        "symbol": symbol,
        "price": price,
        "time": time_label,
        "prev_close": prev_close,
        "today_open": today_open,
        "gap_pct": None if gap is None else round(gap, 2),
        "high_so_far": hsf,
        "atr14_pct": round(atr_today, 2),
        "days_used": int(len(u)),
        "range_all_days": band(z_all, scale_today, price, hsf),
    }

    # similar-gap days: the 60 past days whose gap was nearest today's
    if gap is not None:
        near = u.assign(dist=(u["gap_pct"] - gap).abs()).nsmallest(60, "dist")
        res["range_similar_gap"] = band(near["z"].values, scale_today, price, hsf)
        res["similar_gap_span_pct"] = [round(near["gap_pct"].min(), 2), round(near["gap_pct"].max(), 2)]

    # chance of a NEW high (above today's high so far), and how far if it happens
    moves = z_all * scale_today
    hsf_gap = (hsf / price - 1) * 100
    broke = moves[moves > hsf_gap + 1e-9]
    res["new_high_prob"] = round(float(len(broke) / len(moves)) * 100, 1)
    if return_moves:
        res["moves_pct"] = moves  # % rise from the current price on each past day, scaled to today
    if len(broke) >= 10:
        res["if_new_high"] = {f"P{p}": price * (1 + float(np.percentile(broke, p)) / 100)
                              for p in (50, 75, 90)}
        if upper_band:
            res["if_new_high"] = {p: min(v, upper_band) for p, v in res["if_new_high"].items()}

    # chance the high reaches +x% above the current price
    res["touch_prob"] = {f"+{x}%": round(float((moves >= x).mean()) * 100, 1) for x in TOUCH_LEVELS}

    if upper_band:
        for k in ("range_all_days", "range_similar_gap"):
            if k in res:
                res[k] = {p: min(v, upper_band) for p, v in res[k].items()}

    # walk-forward check: predict each of the last N days from earlier days only
    test_days = list(u.index[-check_days:])
    hits = {p: 0 for p in PCTS}
    n = 0
    nh_pred, nh_real = [], []
    for day in test_days:
        past = u.loc[u.index < day]
        if len(past) < 60:
            continue
        atr_d = u.at[day, "scale"]
        gap_d = (u.at[day, "hsf"] / u.at[day, "price_t"] - 1) * 100
        nh_pred.append(float((past["z"].values * atr_d > gap_d + 1e-9).mean()))
        nh_real.append(u.at[day, "up_pct"] > gap_d + 1e-9)
        n += 1
        for p in PCTS:
            if u.at[day, "up_pct"] <= np.percentile(past["z"].values, p) * atr_d:
                hits[p] += 1
    if n:
        res["check"] = {"days": n, **{f"P{p}": round(hits[p] / n * 100) for p in PCTS},
                        "new_high_predicted": round(np.mean(nh_pred) * 100),
                        "new_high_actual": round(np.mean(nh_real) * 100)}
    if rounded:
        for k in ("prev_close", "high_so_far"):
            res[k] = round(res[k], 2)
        for k in ("range_all_days", "range_similar_gap", "if_new_high"):
            if k in res:
                res[k] = {p: round(v, 2) for p, v in res[k].items()}
    return res


def flip(c: pd.DataFrame) -> pd.DataFrame:
    """Mirror prices (p -> 1/p) so a fall becomes a rise: the day-high maths then gives the day low."""
    f = c.copy()
    f["open"], f["close"] = 1 / c["open"], 1 / c["close"]
    f["high"], f["low"] = 1 / c["low"], 1 / c["high"]
    return f


def estimate_low(hist: pd.DataFrame, today_c: pd.DataFrame, price: float, cutoff: int, *,
                 lso_in: float | None = None, lower_band: float | None = None,
                 prev_close_in: float | None = None, open_in: float | None = None, **kw) -> dict:
    """Same as estimate() but for the day LOW. P25 = shallowest low, P95 = deepest.
    Keys keep their high-side names (new_high_prob = chance of a new LOW, high_so_far = low so far)."""
    inv = lambda x: None if x is None else 1 / x
    r = estimate(flip(hist), flip(today_c), 1 / price, cutoff, hsf_in=inv(lso_in), upper_band=inv(lower_band),
                 prev_close_in=inv(prev_close_in), open_in=inv(open_in), rounded=False, **kw)
    r["price"] = price
    for k in ("prev_close", "today_open", "high_so_far"):
        if r.get(k):
            r[k] = round(1 / r[k], 2)
    if r.get("gap_pct") is not None:
        r["gap_pct"] = round((1 / (1 + r["gap_pct"] / 100) - 1) * 100, 2)
    for k in ("range_all_days", "range_similar_gap", "if_new_high"):
        if k in r:
            r[k] = {p: round(1 / v, 2) for p, v in r[k].items()}
    if "similar_gap_span_pct" in r:
        r["similar_gap_span_pct"] = sorted(round((1 / (1 + g / 100) - 1) * 100, 2) for g in r["similar_gap_span_pct"])
    r["touch_prob"] = {k.replace("+", "-"): v for k, v in r["touch_prob"].items()}
    r["side"] = "low"
    return r
