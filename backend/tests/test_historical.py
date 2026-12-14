from datetime import date, datetime

import pytest

from app.kite.historical import TIMEFRAMES, chunk_range, validate_candle
from app.market.calendar import IST

FIVE = TIMEFRAMES["5m"]


def candle(ts, o=100, h=101, l=99, c=100.5, v=1000):
    return {"date": ts, "open": o, "high": h, "low": l, "close": c, "volume": v}


def test_chunk_range_respects_max_days():
    chunks = chunk_range(date(2026, 1, 1), date(2026, 3, 31), 60)
    assert chunks == [(date(2026, 1, 1), date(2026, 3, 1)), (date(2026, 3, 2), date(2026, 3, 31))]


def test_chunk_range_single_day():
    assert chunk_range(date(2026, 1, 5), date(2026, 1, 5), 60) == [(date(2026, 1, 5), date(2026, 1, 5))]


def test_chunk_range_rejects_reversed_range():
    with pytest.raises(ValueError):
        chunk_range(date(2026, 2, 1), date(2026, 1, 1), 60)


def test_valid_candle_is_normalized_to_decimal():
    out, reason = validate_candle(candle(datetime(2026, 10, 9, 9, 20, tzinfo=IST)), FIVE)
    assert reason is None
    assert str(out["close"]) == "100.5"


@pytest.mark.parametrize(
    "raw,reason",
    [
        (candle(datetime(2026, 10, 9, 9, 20)), "missing_or_naive_timestamp"),
        (candle(datetime(2026, 10, 9, 9, 20, tzinfo=IST), h=99.5), "inconsistent_ohlc"),
        (candle(datetime(2026, 10, 9, 9, 20, tzinfo=IST), o=0), "non_positive_price"),
        (candle(datetime(2026, 10, 9, 9, 20, tzinfo=IST), v=-1), "negative_volume"),
        (candle(datetime(2026, 10, 2, 9, 20, tzinfo=IST)), "not_a_trading_day"),
        (candle(datetime(2026, 10, 9, 15, 30, tzinfo=IST)), "outside_session"),
        (candle(datetime(2026, 10, 9, 9, 22, tzinfo=IST)), "misaligned_timestamp"),
    ],
)
def test_bad_candles_are_rejected(raw, reason):
    out, got = validate_candle(raw, FIVE)
    assert out is None
    assert got == reason


def test_daily_candles_skip_session_checks():
    out, reason = validate_candle(candle(datetime(2026, 10, 9, 0, 0, tzinfo=IST)), TIMEFRAMES["1d"])
    assert reason is None


def test_fetch_retries_on_read_timeout(monkeypatch):
    import requests

    from app.kite import historical

    monkeypatch.setattr(historical.time, "sleep", lambda s: None)
    calls = []

    class FlakyKite:
        def historical_data(self, *args):
            calls.append(args)
            if len(calls) == 1:
                raise requests.exceptions.ConnectionError("api.kite.trade: Read timed out.")
            return ["candle"]

    result = historical._fetch_with_retry(FlakyKite(), historical._Throttle(0), 1, None, None, "5minute")
    assert result == ["candle"]
    assert len(calls) == 2
