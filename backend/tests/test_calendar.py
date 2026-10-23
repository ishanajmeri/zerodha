from datetime import date, datetime

import pytest

from app.market.calendar import (
    IST,
    UnknownHolidayYear,
    is_trading_day,
    is_within_session,
    kite_token_expiry,
    trading_days,
)


def test_weekends_and_nse_holidays_are_not_trading_days():
    assert is_trading_day(date(2026, 10, 9))  # Friday
    assert not is_trading_day(date(2026, 10, 10))  # Saturday
    assert not is_trading_day(date(2026, 10, 2))  # Gandhi Jayanti
    assert not is_trading_day(date(2026, 1, 15))  # Maharashtra election, added by NSE/CMTR/72260


def test_trading_days_skips_holidays():
    days = trading_days(date(2026, 9, 28), date(2026, 10, 4))
    assert date(2026, 10, 2) not in days
    assert len(days) == 4


def test_unknown_year_fails_closed():
    with pytest.raises(UnknownHolidayYear):
        is_trading_day(date(2031, 3, 4))


def test_session_window_is_half_open():
    assert is_within_session(datetime(2026, 10, 9, 9, 15, tzinfo=IST))
    assert is_within_session(datetime(2026, 10, 9, 15, 29, tzinfo=IST))
    assert not is_within_session(datetime(2026, 10, 9, 15, 30, tzinfo=IST))
    assert not is_within_session(datetime(2026, 10, 9, 9, 14, tzinfo=IST))


def test_naive_timestamps_are_rejected():
    with pytest.raises(ValueError):
        is_within_session(datetime(2026, 10, 9, 10, 0))


def test_kite_token_expires_at_next_6am_ist():
    assert kite_token_expiry(datetime(2026, 10, 9, 8, 30, tzinfo=IST)) == datetime(2026, 10, 10, 6, 0, tzinfo=IST)
    assert kite_token_expiry(datetime(2026, 10, 9, 5, 0, tzinfo=IST)) == datetime(2026, 10, 9, 6, 0, tzinfo=IST)
