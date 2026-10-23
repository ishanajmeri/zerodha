"""NSE cash-market session calendar (IST).

Holidays come from data/nse_holidays.json, which must be filled from NSE's official
trading-holiday circular each year. A year with no entry is treated as unknown and
raises, so we never silently assume a holiday is a trading day.
"""

import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)

HOLIDAYS_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "nse_holidays.json"


class UnknownHolidayYear(LookupError):
    pass


@lru_cache(maxsize=1)
def _load_holidays(path: Path = HOLIDAYS_FILE) -> dict[int, frozenset[date]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[int, frozenset[date]] = {}
    for year, entries in raw.get("years", {}).items():
        days = frozenset(date.fromisoformat(e["date"]) for e in entries)
        if any(d.year != int(year) for d in days):
            raise ValueError(f"Holiday file: entry outside year {year}")
        out[int(year)] = days
    return out


def holidays_for(year: int) -> frozenset[date]:
    holidays = _load_holidays()
    if year not in holidays:
        raise UnknownHolidayYear(
            f"No NSE holiday list for {year}; add it to {HOLIDAYS_FILE.name} from the official NSE circular."
        )
    return holidays[year]


def is_trading_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    return d not in holidays_for(d.year)


def trading_days(start: date, end: date) -> list[date]:
    days = []
    d = start
    while d <= end:
        if is_trading_day(d):
            days.append(d)
        d += timedelta(days=1)
    return days


def session_bounds(d: date) -> tuple[datetime, datetime]:
    return datetime.combine(d, SESSION_OPEN, IST), datetime.combine(d, SESSION_CLOSE, IST)


def to_ist(ts: datetime) -> datetime:
    if ts.tzinfo is None:
        raise ValueError("Naive datetime: market timestamps must be timezone-aware")
    return ts.astimezone(IST)


def is_within_session(ts: datetime) -> bool:
    local = to_ist(ts)
    open_, close = session_bounds(local.date())
    return open_ <= local < close


def kite_token_expiry(login_time: datetime) -> datetime:
    """Kite access tokens are valid until 06:00 IST on the following morning."""
    local = to_ist(login_time)
    six_am = datetime.combine(local.date(), time(6, 0), IST)
    return six_am if local < six_am else six_am + timedelta(days=1)
