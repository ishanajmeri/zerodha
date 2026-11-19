"""Build fixed-interval candles from ticks.

Buckets align to the 09:15 session open (so 5m bars start 09:15, 09:20, ...).
A bucket is emitted when a tick for a later bucket arrives, or when flush(now)
is called after the bucket end plus a grace period. Bar volume comes from the
difference in Kite's cumulative day volume.

The session's first bar takes its open, high and low from the exchange's own day figures when the feed sends
them (Kite full-mode ticks carry the day's official open, high and low): the official open is the pre-open
auction price, not the first tick the feed happened to deliver, and the day's high and low include trades
between ticks. That is the 09:15 candle Kite's historical API returns, which the backtests ran on. Every
other figure already matched it: on 2026-11-18 the live 1m closes and volumes equalled Kite's to the share,
while first-bar opens were up to 1% off (RAIN 163.78 live, 165.50 official). On 2026-11-06 that difference
(NIFTY 50 0.1%, M&M 1.1%) made the screeners pick different stocks live than in the backtest.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.market.calendar import SESSION_OPEN, to_ist


@dataclass
class Bar:
    symbol: str
    ts: datetime  # bucket start, IST
    open: float
    high: float
    low: float
    close: float
    volume: int = 0
    ticks: int = 0


def bucket_start(ts: datetime, minutes: int) -> datetime:
    local = to_ist(ts)
    open_ = local.replace(hour=SESSION_OPEN.hour, minute=SESSION_OPEN.minute, second=0, microsecond=0)
    offset = int((local - open_).total_seconds() // 60)
    return open_ + timedelta(minutes=(offset // minutes) * minutes)


def _opens_session(start: datetime) -> bool:
    return (start.hour, start.minute) == (SESSION_OPEN.hour, SESSION_OPEN.minute)


class BarBuilder:
    def __init__(self, minutes: int, grace_seconds: float = 2.0):
        self.minutes = minutes
        self.grace = timedelta(seconds=grace_seconds)
        self._bars: dict[str, Bar] = {}
        self._cum_volume: dict[str, int] = {}  # cumulative volume at the end of the last bar
        self._last_emitted: dict[str, datetime] = {}

    def on_tick(self, symbol: str, price: float, ts: datetime, cum_volume: int | None = None,
                day_open: float | None = None, day_high: float | None = None,
                day_low: float | None = None) -> list[Bar]:
        if price <= 0:
            return []
        start = bucket_start(ts, self.minutes)
        done: list[Bar] = []
        last = self._last_emitted.get(symbol)
        if last is not None and start <= last:
            return []  # late tick for an already-emitted bucket
        bar = self._bars.get(symbol)
        if bar is not None and start < bar.ts:
            return []
        if bar is not None and start > bar.ts:
            done.append(self._bars.pop(symbol))
            self._roll_volume(done[-1])
            bar = None
        if bar is None:
            bar = self._bars[symbol] = Bar(symbol, start, price, price, price, price)
            if cum_volume is not None:
                self._cum_volume.setdefault(symbol, cum_volume)
        bar.high, bar.low, bar.close = max(bar.high, price), min(bar.low, price), price
        if day_open and _opens_session(start):
            # During the first bar the day's open/high/low are that bar's. Ignore figures that can't be today's.
            high, low = day_high or day_open, day_low or day_open
            if low <= day_open <= high and low <= price <= high:
                bar.open, bar.high, bar.low = day_open, max(bar.high, high), min(bar.low, low)
        bar.ticks += 1
        if cum_volume is not None:
            bar.volume = max(cum_volume - self._cum_volume[symbol], 0)
        return done

    def _roll_volume(self, bar: Bar) -> None:
        self._cum_volume[bar.symbol] = self._cum_volume.get(bar.symbol, 0) + bar.volume
        self._last_emitted[bar.symbol] = bar.ts

    def flush(self, now: datetime) -> list[Bar]:
        done = []
        for symbol, bar in list(self._bars.items()):
            if now >= bar.ts + timedelta(minutes=self.minutes) + self.grace:
                done.append(self._bars.pop(symbol))
                self._roll_volume(done[-1])
        return done
