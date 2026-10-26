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
    drift_pct                      average intraday return, in %, from the open of the session's second bar to
                                   the close of its last bar before `drift_exit`, over the previous
                                   `drift_sessions` sessions (stocks that keep falling during market hours)
    turnover_cr                    average daily traded value (close x volume) in ₹ crore, previous 20 sessions
    sessions_before                number of earlier sessions in the data (history available for the screens)
    """
    sd = df["session_date"]
    bar_index = df.groupby(sd).cumcount()
    daily = df.groupby(sd, sort=True).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                                          close=("close", "last"))
    prev = daily.shift()
    rng = ((daily["high"] - daily["low"]) / daily["close"]).rolling(range_sessions, min_periods=5).mean().shift()
    out = pd.DataFrame(index=df.index)
    out["prev_close"] = sd.map(prev["close"])
    out["prev_high"] = sd.map(prev["high"])
    out["prev_low"] = sd.map(prev["low"])
    out["gap_pct"] = sd.map(daily["open"] / prev["close"] - 1) * 100
    out["range_pct"] = sd.map(rng) * 100
    out["day_high"] = df["high"].groupby(sd).cummax()
    out["day_low"] = df["low"].groupby(sd).cummin()
    cum = df["volume"].groupby(sd).cumsum()
    # Same bar of earlier sessions; groupby keeps chronological order within each bar index.
    base = cum.groupby(bar_index).transform(lambda s: s.shift().rolling(rvol_sessions, min_periods=5).mean())
    out["rvol"] = cum / base.replace(0, np.nan)
    entry = df["open"].where(bar_index == 1).groupby(sd).first()
    before_exit = df["close"].where(df["ts"].dt.time < drift_exit) if "ts" in df else df["close"]
    exit_ = before_exit.groupby(sd).last()
    drift = ((exit_ / entry - 1) * 100).rolling(drift_sessions, min_periods=max(5, drift_sessions // 2)).mean().shift()
    out["drift_pct"] = sd.map(drift)
    value = (df["close"] * df["volume"]).groupby(sd).sum() / 1e7
    out["turnover_cr"] = sd.map(value.rolling(20, min_periods=5).mean().shift())
    out["sessions_before"] = sd.map(pd.Series(range(len(daily)), index=daily.index))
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
