from datetime import date, datetime, time, timedelta

import pandas as pd

from app.db import connect
from app.market.calendar import IST

# Research math runs in float64; the database keeps exact NUMERIC prices.
_SQL = """
SELECT i.tradingsymbol AS symbol, c.candle_start AS ts, c.open, c.high, c.low, c.close, c.volume
FROM candles c JOIN instruments i ON i.id = c.instrument_id
WHERE i.tradingsymbol = ANY(%(symbols)s) AND c.timeframe = %(tf)s AND c.is_complete
  AND c.candle_start >= %(start)s AND c.candle_start < %(end)s
ORDER BY c.candle_start, i.tradingsymbol
"""


def load_bars(symbols: list[str], timeframe: str, start: date, end: date) -> pd.DataFrame:
    with connect() as conn:
        rows = conn.execute(_SQL, {
            "symbols": symbols,
            "tf": timeframe,
            "start": datetime.combine(start, time.min, IST),
            "end": datetime.combine(end + timedelta(days=1), time.min, IST),
        }).fetchall()
    df = pd.DataFrame(rows, columns=["symbol", "ts", "open", "high", "low", "close", "volume"])
    if df.empty:
        return df.assign(session_date=pd.Series(dtype=object))
    df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(IST)
    for col in ("open", "high", "low", "close"):
        df[col] = df[col].astype(float)
    df["volume"] = df["volume"].astype("int64")
    df["session_date"] = df["ts"].dt.date
    return df
