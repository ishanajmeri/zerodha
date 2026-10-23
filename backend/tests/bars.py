"""Helpers for building bar frames in tests."""

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from app.market.calendar import IST, trading_days


def session_times(d: date, minutes: int = 5) -> list[datetime]:
    start = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
    return [start + timedelta(minutes=minutes * i) for i in range(375 // minutes)]


def make_bars(symbol: str, rows: list[tuple], d: date = date(2026, 10, 5)) -> pd.DataFrame:
    """rows: (open, high, low, close[, volume]) for consecutive 5m bars starting 09:15."""
    times = session_times(d)
    data = []
    for ts, r in zip(times, rows):
        o, h, l, c, *v = r
        data.append({"symbol": symbol, "ts": ts, "session_date": d, "open": o, "high": h, "low": l,
                     "close": c, "volume": v[0] if v else 1000})
    return pd.DataFrame(data)


def random_walk(symbol: str, start: date, end: date, seed: int = 0, price: float = 250.0) -> pd.DataFrame:
    """Plausible 5m bars over the trading days in [start, end]."""
    rng = np.random.default_rng(seed)
    data = []
    for d in trading_days(start, end):
        drift = rng.normal(0, 0.0004)
        for ts in session_times(d):
            o = price
            c = max(1.0, o * (1 + drift + rng.normal(0, 0.002)))
            h = max(o, c) * (1 + abs(rng.normal(0, 0.001)))
            l = min(o, c) * (1 - abs(rng.normal(0, 0.001)))
            data.append({"symbol": symbol, "ts": ts, "session_date": d, "open": round(o, 2), "high": round(h, 2),
                         "low": round(l, 2), "close": round(c, 2), "volume": int(rng.lognormal(9, 0.6))})
            price = c
    return pd.DataFrame(data)
