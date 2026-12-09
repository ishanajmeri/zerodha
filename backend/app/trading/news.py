"""order_fade's stock list for the day: the overnight order wins from NSE, handed to the session's screener."""

import logging
import queue
import threading
from datetime import date, datetime, timedelta

from app.market.calendar import IST, SESSION_OPEN

log = logging.getLogger(__name__)

AFTER_OPEN = timedelta(seconds=15)  # the list is complete once the market has opened
RETRY = timedelta(seconds=20)


def _overnight_order_wins(day: date) -> dict[str, datetime]:
    from app.market.news import overnight_order_wins

    return overnight_order_wins(day)


class OrderWinNews:
    """Until a list arrives the screener may pick nothing (PaperSession starts order_fade with an empty one).

    `load` fetches now and waits for the answer: before the open it gives the list so far, after it the complete
    one. `poll`, called on every pass of the live loop, fetches the complete list just after the open in a
    background thread, so ticks are never kept waiting on NSE, and retries a failed fetch until the screener
    picks. If NSE never answers, the last list that did arrive stands; with none at all there is no trade.
    """

    def __init__(self, session, store, day: date, fetch=_overnight_order_wins):
        self.session, self.store, self.day, self.fetch = session, store, day, fetch
        self.open_at = datetime.combine(day, SESSION_OPEN, IST)
        self.give_up_at = self.open_at + timedelta(minutes=session.minutes * session.in_play.select_bar)
        self.due: datetime | None = self.open_at + AFTER_OPEN  # None: the complete list is in, or we gave up
        self.loaded = False  # a list (complete or not) has arrived
        self._job: queue.Queue | None = None
        self._asked_at = self.open_at

    def load(self, now: datetime, at: datetime | None = None) -> None:
        """`at`: the time to record the list under (a replay passes the session's own clock)."""
        self._apply(self._fetch(), now, at or now)

    def poll(self, now: datetime) -> None:
        if self.due is None:
            return
        if self._job is None:
            if now >= self.due:
                self._asked_at, self._job = now, queue.Queue(maxsize=1)
                threading.Thread(target=lambda q=self._job: q.put(self._fetch()), daemon=True).start()
            return
        try:
            result = self._job.get_nowait()
        except queue.Empty:
            return
        self._job = None
        self._apply(result, self._asked_at, now)
        if self.due is None:
            return
        if now < self.give_up_at:
            self.due = now + RETRY
            return
        self.due = None
        self.store.risk_event(
            self.day, "warning", "order_wins_unavailable",
            "NSE announcements could not be read after the open; "
            + ("using the list from before the open" if self.loaded else "no order_fade trade today"),
            {"error": str(result)[:300], "symbols": list(self.session.in_play.news_symbols or ())}, now)

    def _fetch(self):
        try:
            return self.fetch(self.day)
        except Exception as e:  # noqa: BLE001 - NSE being down must never stop the trader
            log.warning("NSE announcements fetch failed: %s", e)
            return e

    def _apply(self, result, asked_at: datetime, at: datetime) -> None:
        if isinstance(result, Exception):
            return
        self.session.set_news_symbols(result)
        self.loaded = True
        if asked_at < self.open_at:
            log.info("Order wins announced so far: %s", ", ".join(sorted(result)) or "none")
            return
        self.due = None
        in_pool = sorted(s for s in result if s in self.session.instruments)
        log.info("Order wins announced since the last close: %s (in the pool: %s)",
                 ", ".join(sorted(result)) or "none", ", ".join(in_pool) or "none")
        self.store.risk_event(
            self.day, "info", "order_wins",
            f"Order wins announced since the last close: {len(result)} stock(s), in the pool: "
            f"{', '.join(in_pool) or 'none'}",
            {"in_pool": in_pool, "announced_at": {s: t.isoformat() for s, t in sorted(result.items())}}, at)
