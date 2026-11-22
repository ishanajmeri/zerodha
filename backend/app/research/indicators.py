"""Causal indicators: every value at bar i uses only bars <= i.

Input frame: one symbol, sorted by ts, columns ts, session_date, open, high, low,
close, volume. EMAs/RSI/ATR run continuously across sessions; VWAP and the opening
range reset each session.
"""

from datetime import time

import numpy as np
import pandas as pd


def ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def wilder(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(alpha=1 / period, adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = wilder(delta.clip(lower=0), period)
    loss = wilder(-delta.clip(upper=0), period)
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(loss != 0, 100.0).where(close.notna())


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()], axis=1
    ).max(axis=1)
    return wilder(tr, period)


def session_vwap(df: pd.DataFrame) -> pd.Series:
    typical = (df["high"] + df["low"] + df["close"]) / 3
    pv = (typical * df["volume"]).groupby(df["session_date"]).cumsum()
    vol = df["volume"].groupby(df["session_date"]).cumsum()
    return (pv / vol.replace(0, np.nan)).fillna(typical)


def opening_range(df: pd.DataFrame, bars: int) -> tuple[pd.Series, pd.Series]:
    """High/low of the first `bars` bars of each session, NaN until the range is complete."""
    idx = df.groupby("session_date").cumcount()
    in_range = idx < bars
    hi = df["high"].where(in_range).groupby(df["session_date"]).transform("max")
    lo = df["low"].where(in_range).groupby(df["session_date"]).transform("min")
    # Only bars after the range has closed may see it; earlier bars would be looking ahead.
    available = idx >= bars
    return hi.where(available), lo.where(available)


def session_context(df: pd.DataFrame, rvol_sessions: int = 20, range_sessions: int = 14, drift_sessions: int = 20,
                    drift_exit: time = time(14, 50)) -> pd.DataFrame:
    """Per-bar session context, all causal:
    prev_close/prev_high/prev_low  previous session's close/high/low
    gap_pct                        today's first open vs prev_close
    day_high/day_low               session extremes up to and including this bar
    rvol                           session volume so far vs the average volume by the same bar of the
                                   previous `rvol_sessions` sessions
    range_pct                      average (high-low)/close of the previous `range_sessions` sessions
    range3_pct                     the same over the previous 3 sessions only, in % (has the stock been quiet lately)
    drift_pct                      average intraday return, in %, from the open of the session's second bar to
                                   the close of its last bar before `drift_exit`, over the previous
                                   `drift_sessions` sessions (stocks that keep falling during market hours)
    turnover_cr                    average daily traded value (close x volume) in ₹ crore, previous 20 sessions
    sessions_before                number of earlier sessions in the data (history available for the screens)
    day_open                       the session's first open
    noise_sigma                    average |close / day_open - 1| at this time of day over the previous
                                   NOISE_SESSIONS sessions: how far the stock usually is from its open by now
    ret_3bars_pct                  this bar's close vs the open of the bar two before it, in % (the last 15
                                   minutes on 5m bars); NaN for the session's first two bars
    """
    sd = df["session_date"]
    bar_index = df.groupby(sd).cumcount()
    daily = df.groupby(sd, sort=True).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                                          close=("close", "last"))
    prev = _daily_stats(df, daily, range_sessions, drift_sessions, drift_exit).shift()
    out = pd.DataFrame(index=df.index)
    out["prev_close"] = sd.map(prev["prev_close"])
    out["prev_high"] = sd.map(prev["prev_high"])
    out["prev_low"] = sd.map(prev["prev_low"])
    out["gap_pct"] = sd.map(daily["open"] / prev["prev_close"] - 1) * 100
    out["range_pct"] = sd.map(prev["range_pct"])
    out["range3_pct"] = sd.map(prev["range3_pct"])
    out["day_high"] = df["high"].groupby(sd).cummax()
    out["day_low"] = df["low"].groupby(sd).cummin()
    cum = df["volume"].groupby(sd).cumsum()
    # Same bar of earlier sessions; groupby keeps chronological order within each bar index.
    base = cum.groupby(bar_index).transform(lambda s: s.shift().rolling(rvol_sessions, min_periods=5).mean())
    out["rvol"] = cum / base.replace(0, np.nan)
    out["drift_pct"] = sd.map(prev["drift_pct"])
    out["turnover_cr"] = sd.map(prev["turnover_cr"])
    out["sessions_before"] = sd.map(pd.Series(range(len(daily)), index=daily.index))
    out["day_open"] = sd.map(daily["open"])
    out["ret_3bars_pct"] = (df["close"] / df["open"].groupby(sd).shift(2) - 1) * 100
    if "ts" in df:
        slot = df["ts"].dt.time
        move = (df["close"] / out["day_open"] - 1).abs()
        out["noise_sigma"] = move.groupby(slot).transform(
            lambda s: s.shift().rolling(NOISE_SESSIONS, min_periods=NOISE_SESSIONS).mean())
    else:
        out["noise_sigma"] = np.nan
    return out


NOISE_SESSIONS = 14


def noise_bands(day_open, prev_close, sigma):
    """Noise-area bands (Zarattini, Aziz & Barbon 2024): outside them, the move so far is more than usual.
    Works on scalars or Series."""
    upper = np.maximum(day_open, prev_close) * (1 + sigma)
    lower = np.minimum(day_open, prev_close) * (1 - sigma)
    return upper, lower


def noise_strength(close, day_open, prev_close, sigma):
    """(side, strength): +1 above the upper band, -1 below the lower one, 0 inside; strength is the distance
    beyond the band in sigmas. Works on scalars or Series (then NaN strength where inside or unknown)."""
    upper, lower = noise_bands(day_open, prev_close, sigma)
    up = (close / upper - 1) / sigma
    down = (1 - close / lower) / sigma
    side = np.where(close > upper, 1, np.where(close < lower, -1, 0))
    strength = np.where(side == 1, up, np.where(side == -1, down, np.nan))
    if np.ndim(side) == 0:
        return int(side), float(strength)
    return pd.Series(side, index=close.index), pd.Series(strength, index=close.index)


def breakout_follow_through(close, vwap, gap_pct, side):
    """(vwap_ext_pct, trend_gap_pct) for a breakout to `side` (+1/-1): how far, in %, the close is beyond VWAP,
    and how far the day opened beyond the previous close, both measured in the breakout's direction.
    Works on scalars or Series."""
    return (close / vwap - 1) * 100 * side, gap_pct * side


def _daily_stats(df: pd.DataFrame, daily: pd.DataFrame, range_sessions: int, drift_sessions: int,
                 drift_exit: time) -> pd.DataFrame:
    """Per session (rows of `daily`), the context it hands the next session; session_context shifts it by one."""
    sd = df["session_date"]
    bar_index = df.groupby(sd).cumcount()
    out = pd.DataFrame(index=daily.index)
    out["prev_close"] = daily["close"]
    out["prev_high"] = daily["high"]
    out["prev_low"] = daily["low"]
    rng = (daily["high"] - daily["low"]) / daily["close"]
    out["range_pct"] = rng.rolling(range_sessions, min_periods=5).mean() * 100
    out["range3_pct"] = rng.rolling(3).mean() * 100
    entry = df["open"].where(bar_index == 1).groupby(sd).first()
    before_exit = df["close"].where(df["ts"].dt.time < drift_exit) if "ts" in df else df["close"]
    exit_ = before_exit.groupby(sd).last()
    drift = (exit_ / entry - 1) * 100
    out["drift_pct"] = drift.rolling(drift_sessions, min_periods=max(5, drift_sessions // 2)).mean()
    value = (df["close"] * df["volume"]).groupby(sd).sum() / 1e7
    out["turnover_cr"] = value.rolling(20, min_periods=5).mean()
    return out


CONTEXT_COLUMNS = ("prev_close", "prev_high", "prev_low", "range_pct", "range3_pct", "drift_pct", "turnover_cr")


def next_session_context(df: pd.DataFrame, rvol_sessions: int = 20, range_sessions: int = 14,
                         drift_sessions: int = 20, drift_exit: time = time(14, 50)) -> dict:
    """What session_context gives the session after the last one in `df`, all known before it opens:
    the CONTEXT_COLUMNS, sessions_before, and rvol_base (bar index -> average cumulative volume by that
    bar over the last `rvol_sessions` sessions)."""
    if df.empty:
        return {**dict.fromkeys(CONTEXT_COLUMNS, np.nan), "sessions_before": 0, "rvol_base": {}, "noise_sigma": {}}
    sd = df["session_date"]
    daily = df.groupby(sd, sort=True).agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
    last = _daily_stats(df, daily, range_sessions, drift_sessions, drift_exit).iloc[-1]
    bar_index = df.groupby(sd).cumcount()
    cum = df["volume"].groupby(sd).cumsum()
    recent = cum.groupby(bar_index).cumcount(ascending=False) < rvol_sessions
    stats = cum[recent].groupby(bar_index[recent]).agg(["mean", "count"])
    base = stats["mean"].where(stats["count"] >= 5).dropna()
    noise = {}
    if "ts" in df:
        slot = df["ts"].dt.time
        move = (df["close"] / df["open"].groupby(sd).transform("first") - 1).abs()
        recent = move.groupby(slot).cumcount(ascending=False) < NOISE_SESSIONS
        s = move[recent].groupby(slot[recent]).agg(["mean", "count"])
        noise = s["mean"].where(s["count"] >= NOISE_SESSIONS).dropna().to_dict()
    return {**{k: float(last[k]) for k in CONTEXT_COLUMNS}, "sessions_before": len(daily),
            "rvol_base": base.to_dict(), "noise_sigma": noise}


def session_features(today: pd.DataFrame, ctx: dict) -> pd.DataFrame:
    """bar_index and session_context's columns for one symbol's bars of a single session, given that
    session's next_session_context: no indicators, no pass over earlier sessions."""
    out = today.reset_index(drop=True)
    out["bar_index"] = np.arange(len(out))
    for k in CONTEXT_COLUMNS:
        out[k] = ctx[k]
    out["gap_pct"] = (out["open"].iloc[0] / ctx["prev_close"] - 1) * 100 if len(out) else np.nan
    out["day_high"] = out["high"].cummax()
    out["day_low"] = out["low"].cummin()
    out["rvol"] = out["volume"].cumsum() / out["bar_index"].map(ctx["rvol_base"]).replace(0, np.nan)
    out["sessions_before"] = ctx["sessions_before"]
    out["day_open"] = out["open"].iloc[0] if len(out) else np.nan
    out["ret_3bars_pct"] = (out["close"] / out["open"].shift(2) - 1) * 100
    out["noise_sigma"] = pd.to_datetime(out["ts"]).dt.time.map(ctx.get("noise_sigma", {})).astype(float) \
        if len(out) else np.nan
    out["vwap"] = session_vwap(out) if len(out) else np.nan
    return out


def add_features(
    df: pd.DataFrame,
    ema_fast: int = 20,
    ema_slow: int = 50,
    rsi_period: int = 14,
    atr_period: int = 14,
    volume_window: int = 20,
    opening_range_bars: int = 3,
) -> pd.DataFrame:
    out = df.copy()
    out["bar_index"] = out.groupby("session_date").cumcount()
    out["ema_fast"] = ema(out["close"], ema_fast)
    out["ema_slow"] = ema(out["close"], ema_slow)
    out["rsi"] = rsi(out["close"], rsi_period)
    out["atr"] = atr(out, atr_period)
    out["vwap"] = session_vwap(out)
    # Excludes the current bar so a volume spike is compared to what came before it.
    out["volume_avg"] = out["volume"].shift().rolling(volume_window, min_periods=volume_window).mean()
    out["or_high"], out["or_low"] = opening_range(out, opening_range_bars)
    return pd.concat([out, session_context(out)], axis=1)
