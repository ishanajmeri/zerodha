"""Historical candle backfill from Kite into the candles table.

Ranges are split into chunks that respect Kite's per-request day limits, requests
are throttled under the 3 req/s historical limit, and every candle is validated
before it is stored. Upserts make reruns safe.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

import requests
from kiteconnect import exceptions as kite_exc
from psycopg.types.json import Jsonb

from app.config import settings
from app.db import connect
from app.kite.client import ReadOnlyKite
from app.market.calendar import IST, SESSION_OPEN, is_trading_day, is_within_session, to_ist

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Timeframe:
    key: str  # our candles.timeframe value
    kite_interval: str
    minutes: int | None  # None for daily
    max_days_per_request: int


TIMEFRAMES = {
    tf.key: tf
    for tf in (
        Timeframe("1m", "minute", 1, 60),
        Timeframe("3m", "3minute", 3, 100),
        Timeframe("5m", "5minute", 5, 100),
        Timeframe("15m", "15minute", 15, 200),
        Timeframe("1d", "day", None, 2000),
    )
}


def chunk_range(start: date, end: date, max_days: int) -> list[tuple[date, date]]:
    if end < start:
        raise ValueError("end must not be before start")
    chunks = []
    cur = start
    while cur <= end:
        chunk_end = min(cur + timedelta(days=max_days - 1), end)
        chunks.append((cur, chunk_end))
        cur = chunk_end + timedelta(days=1)
    return chunks


def validate_candle(raw: dict, tf: Timeframe) -> tuple[dict | None, str | None]:
    """Return (normalized candle, None) or (None, rejection reason)."""
    ts = raw.get("date")
    if not isinstance(ts, datetime) or ts.tzinfo is None:
        return None, "missing_or_naive_timestamp"
    ts = to_ist(ts)
    try:
        o, h, l, c = (Decimal(str(raw[k])) for k in ("open", "high", "low", "close"))
        volume = int(raw.get("volume") or 0)
    except (KeyError, ValueError, ArithmeticError):
        return None, "unparseable_values"
    if min(o, h, l, c) <= 0:
        return None, "non_positive_price"
    if h < max(o, c, l) or l > min(o, c, h):
        return None, "inconsistent_ohlc"
    if volume < 0:
        return None, "negative_volume"
    if not is_trading_day(ts.date()):
        return None, "not_a_trading_day"
    if tf.minutes is not None:
        if not is_within_session(ts):
            return None, "outside_session"
        minutes_since_open = (ts.hour * 60 + ts.minute) - (SESSION_OPEN.hour * 60 + SESSION_OPEN.minute)
        if ts.second or minutes_since_open % tf.minutes:
            return None, "misaligned_timestamp"
    return {"candle_start": ts, "open": o, "high": h, "low": l, "close": c, "volume": volume}, None


def candle_end(start: datetime, tf: Timeframe) -> datetime:
    if tf.minutes is None:
        return datetime.combine(start.date() + timedelta(days=1), datetime.min.time(), IST)
    return start + timedelta(minutes=tf.minutes)


@dataclass
class BackfillResult:
    symbol: str
    timeframe: str
    requests: int = 0
    stored: int = 0
    rejected: dict[str, int] = field(default_factory=dict)


class _Throttle:
    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._last = 0.0

    def wait(self) -> None:
        delay = self._last + self.min_interval - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self._last = time.monotonic()


def _fetch_with_retry(kite: ReadOnlyKite, throttle: _Throttle, token: int, frm: datetime, to: datetime, interval: str):
    for attempt in range(4):
        throttle.wait()
        try:
            return kite.historical_data(token, frm, to, interval)
        except kite_exc.TokenException:
            raise  # session expired: needs a fresh login, retrying won't help
        # Timeouts and dropped connections come out of the SDK as plain requests errors, not Kite exceptions.
        except (kite_exc.NetworkException, kite_exc.DataException, kite_exc.GeneralException,
                requests.exceptions.RequestException) as e:
            if attempt == 3:
                raise
            backoff = 2**attempt
            log.warning("historical_data failed (%s); retrying in %ss", e, backoff)
            time.sleep(backoff)


def _instrument(conn, symbol: str) -> dict:
    row = conn.execute(
        "SELECT id, instrument_token FROM instruments WHERE exchange = 'NSE' AND tradingsymbol = %s AND is_active",
        (symbol,),
    ).fetchone()
    if row is None:
        raise LookupError(f"Unknown or inactive NSE symbol {symbol!r}; run sync-instruments first")
    return row


def backfill_symbol(
    kite: ReadOnlyKite,
    symbol: str,
    timeframe: str,
    start: date,
    end: date,
    throttle: _Throttle | None = None,
) -> BackfillResult:
    tf = TIMEFRAMES[timeframe]
    throttle = throttle or _Throttle(settings.kite_historical_min_interval_seconds)
    result = BackfillResult(symbol=symbol, timeframe=timeframe)
    with connect() as conn:
        inst = _instrument(conn, symbol)

    for chunk_start, chunk_end in chunk_range(start, end, tf.max_days_per_request):
        frm = datetime.combine(chunk_start, datetime.min.time())
        to = datetime.combine(chunk_end, datetime.max.time().replace(microsecond=0))
        raw = _fetch_with_retry(kite, throttle, inst["instrument_token"], frm, to, tf.kite_interval)
        result.requests += 1

        now = datetime.now(IST)
        rows, seen = [], set()
        for r in raw or []:
            candle, reason = validate_candle(r, tf)
            if candle is None:
                result.rejected[reason] = result.rejected.get(reason, 0) + 1
                continue
            if candle["candle_start"] in seen:
                result.rejected["duplicate"] = result.rejected.get("duplicate", 0) + 1
                continue
            seen.add(candle["candle_start"])
            candle["is_complete"] = candle_end(candle["candle_start"], tf) <= now
            rows.append(candle)

        if rows:
            _store(inst["id"], tf.key, rows)
            result.stored += len(rows)

    _record_state(inst["id"], tf.key, result)
    return result


def _store(instrument_id: int, timeframe: str, rows: list[dict]) -> None:
    with connect() as conn, conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO candles (instrument_id, timeframe, candle_start, open, high, low, close, volume,
                                 source, is_complete)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'historical', %s)
            ON CONFLICT (instrument_id, timeframe, candle_start) DO UPDATE SET
                open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
                close = EXCLUDED.close, volume = EXCLUDED.volume,
                source = EXCLUDED.source, is_complete = EXCLUDED.is_complete
            """,
            [
                (instrument_id, timeframe, r["candle_start"], r["open"], r["high"], r["low"], r["close"],
                 r["volume"], r["is_complete"])
                for r in rows
            ],
        )


def _record_state(instrument_id: int, timeframe: str, result: BackfillResult) -> None:
    rejected = sum(result.rejected.values())
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO candle_ingestion_state (instrument_id, timeframe, earliest_candle, latest_candle,
                                                rows_ingested, rows_rejected)
            SELECT %(iid)s, %(tf)s, min(candle_start), max(candle_start), %(stored)s, %(rejected)s
            FROM candles WHERE instrument_id = %(iid)s AND timeframe = %(tf)s
            ON CONFLICT (instrument_id, timeframe) DO UPDATE SET
                earliest_candle = EXCLUDED.earliest_candle,
                latest_candle = EXCLUDED.latest_candle,
                rows_ingested = candle_ingestion_state.rows_ingested + EXCLUDED.rows_ingested,
                rows_rejected = candle_ingestion_state.rows_rejected + EXCLUDED.rows_rejected,
                updated_at = now()
            """,
            {"iid": instrument_id, "tf": timeframe, "stored": result.stored, "rejected": rejected},
        )
        if rejected:
            conn.execute(
                """
                INSERT INTO system_events (component, event_type, severity, message, payload)
                VALUES ('historical', 'candles_rejected', 'warning', %s, %s)
                """,
                (
                    f"{rejected} candles rejected for {result.symbol} {timeframe}",
                    Jsonb(result.rejected),
                ),
            )
