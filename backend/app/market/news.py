"""NSE corporate announcements: which stocks announced an order win since the last close.

Read-only, from NSE's public announcements page (an unofficial endpoint: it can change or block us, and then
`overnight_order_wins` raises and the order_fade trader sits the day out).
"""

import logging
import re
from datetime import date, datetime, timedelta

import httpx

from app.market.calendar import IST, SESSION_CLOSE, SESSION_OPEN, is_trading_day

log = logging.getLogger(__name__)

PAGE_URL = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
API_URL = "https://www.nseindia.com/api/corporate-announcements"
# NSE answers a browser, not a script: a browser User-Agent, the cookies its page sets, and redirects followed
# (www.nseindia.com redirects elsewhere; without following it the reply is an empty 301).
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}
TIMEOUT_SECONDS = 10

# NSE's own subject line ("desc") for each announcement.
ORDER_WIN = frozenset({"Bagging/Receiving of orders/contracts", "Awarding of order(s)/contract(s)"})
RESULTS = frozenset({"Financial Result Updates", "Integrated Filing- Financial"})
_RESULTS_TEXT = re.compile(r"financial result|results")


def is_results(desc: str | None, text: str | None) -> bool:
    return desc in RESULTS or (desc == "Outcome of Board Meeting"
                               and bool(_RESULTS_TEXT.search((text or "")[:300].lower())))


def parse_time(value: str | None) -> datetime | None:
    """NSE's '08-Dec-2026 23:34:05' (IST), or None."""
    try:
        return datetime.strptime(value or "", "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
    except ValueError:
        return None


def previous_trading_day(day: date) -> date:
    d = day - timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


def overnight_window(day: date) -> tuple[datetime, datetime]:
    """From the previous session's close up to (not including) `day`'s open."""
    return (datetime.combine(previous_trading_day(day), SESSION_CLOSE, IST), datetime.combine(day, SESSION_OPEN, IST))


def fetch_announcements(start: date, end: date) -> list[dict]:
    """Every equity announcement NSE published from `start` to `end`, both included."""
    with httpx.Client(headers=HEADERS, timeout=TIMEOUT_SECONDS, follow_redirects=True) as client:
        page = client.get(PAGE_URL)
        page.raise_for_status()
        resp = client.get(API_URL, params={"index": "equities", "from_date": f"{start:%d-%m-%Y}",
                                           "to_date": f"{end:%d-%m-%Y}"}, headers={"Referer": str(page.url)})
        resp.raise_for_status()
        rows = resp.json()
    if not isinstance(rows, list):
        raise RuntimeError(f"NSE announcements: unexpected reply ({type(rows).__name__})")
    return rows


def order_wins(rows: list[dict], since: datetime, until: datetime) -> dict[str, datetime]:
    """symbol -> time of its first order-win announcement published in [since, until). A stock that also
    published financial results in that window is left out: the results, not the order, move it."""
    wins: dict[str, datetime] = {}
    results: set[str] = set()
    for r in rows:
        symbol = (r.get("symbol") or "").strip().upper()
        ts = parse_time(r.get("exchdisstime")) or parse_time(r.get("an_dt"))
        if not symbol or ts is None or not since <= ts < until:
            continue
        if is_results(r.get("desc"), r.get("attchmntText")):
            results.add(symbol)
        elif r.get("desc") in ORDER_WIN:
            wins[symbol] = min(ts, wins.get(symbol, ts))
    return {s: t for s, t in wins.items() if s not in results}


def overnight_order_wins(day: date) -> dict[str, datetime]:
    """Stocks that announced an order win between the previous session's close and `day`'s open. Called before
    the open it holds what has been published so far. Raises when NSE can't be read."""
    since, until = overnight_window(day)
    rows = fetch_announcements(since.date(), day)
    if not rows and datetime.now(IST) >= until:
        # Hundreds of filings arrive every evening: an empty list by the open is a broken reply, not a quiet night.
        raise RuntimeError("NSE announcements: empty reply")
    return order_wins(rows, since, until)
