"""Tick sources: Kite WebSocket for live market data, and candle replay for testing."""

import logging
import queue
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterator

import pandas as pd

from app.config import settings
from app.market.calendar import IST

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Tick:
    symbol: str
    price: float
    ts: datetime
    cum_volume: int | None = None
    bid: float | None = None  # best bid/ask from full-mode market depth, when present
    ask: float | None = None
    # The exchange's figures for the day so far (full-mode ticks): the official open, and the day's high and low.
    day_open: float | None = None
    day_high: float | None = None
    day_low: float | None = None


def best_quotes(depth: dict | None) -> tuple[float | None, float | None]:
    """Best bid and ask from a full-mode tick's depth; None where that side is empty (Kite sends 0)."""
    if not depth:
        return None, None
    best = [(depth.get(side) or [{}])[0].get("price") or None for side in ("buy", "sell")]
    return best[0], best[1]


def tick_time(ts: datetime | None, fallback: datetime) -> datetime:
    """KiteTicker builds timestamps with datetime.fromtimestamp, i.e. naive *process-local* time
    (UTC inside Docker, IST on a Mac). Interpret them as local time, then convert to IST."""
    if ts is None:
        return fallback
    return ts.astimezone(IST)


class KiteTickFeed:
    """Streams full-mode ticks from Kite into a queue. Market data only: KiteTicker cannot place orders."""

    def __init__(self, access_token: str, token_to_symbol: dict[int, str]):
        from kiteconnect import KiteTicker

        self.token_to_symbol = token_to_symbol
        self.ticks: queue.Queue[Tick] = queue.Queue()
        self.connected = threading.Event()
        self.failed = threading.Event()
        self.last_error: str | None = None  # cleared on reconnect; only meaningful while disconnected
        self.disconnects = 0
        self.last_disconnect_at: datetime | None = None
        self._ticker = KiteTicker(settings.kite_api_key, access_token, reconnect=True, reconnect_max_tries=300)
        self._ticker.on_ticks = self._on_ticks
        self._ticker.on_connect = self._on_connect
        self._ticker.on_close = self._on_close
        self._ticker.on_error = self._on_error
        self._ticker.on_reconnect = lambda ws, attempt: log.warning("Kite ticker reconnecting (attempt %s)", attempt)
        self._ticker.on_noreconnect = self._on_noreconnect

    def start(self) -> None:
        self._ticker.connect(threaded=True)

    def stop(self) -> None:
        try:
            self._ticker.close()
        except Exception:  # noqa: BLE001 - shutting down anyway
            log.exception("Error closing Kite ticker")

    def _on_connect(self, ws, _response) -> None:
        tokens = list(self.token_to_symbol)
        ws.subscribe(tokens)
        ws.set_mode(ws.MODE_FULL, tokens)
        self.last_error = None
        self.connected.set()
        log.info("Kite ticker connected; subscribed %d instruments", len(tokens))

    def _on_ticks(self, _ws, ticks) -> None:
        now = datetime.now(IST)
        for t in ticks:
            symbol = self.token_to_symbol.get(t.get("instrument_token"))
            if symbol is None or not t.get("last_price"):
                continue
            ts = t.get("exchange_timestamp") or t.get("last_trade_time")
            bid, ask = best_quotes(t.get("depth"))
            day = t.get("ohlc") or {}
            self.ticks.put(Tick(symbol, float(t["last_price"]), tick_time(ts, now), t.get("volume_traded"), bid, ask,
                                day.get("open") or None, day.get("high") or None, day.get("low") or None))

    def _on_close(self, _ws, code, reason) -> None:
        self.connected.clear()
        self.disconnects += 1
        self.last_disconnect_at = datetime.now(IST)
        log.warning("Kite ticker closed: %s %s", code, reason)

    def _on_error(self, _ws, code, reason) -> None:
        self.last_error = f"{code} {reason}"
        log.error("Kite ticker error: %s %s", code, reason)

    def _on_noreconnect(self, _ws) -> None:
        self.connected.clear()
        self.failed.set()
        log.error("Kite ticker gave up reconnecting")


def replay_ticks(bars: pd.DataFrame, minutes: int, steps_per_leg: int = 8) -> Iterator[Tick]:
    """Synthesize an intrabar path for each candle: open -> first extreme -> second extreme -> close,
    with intermediate ticks on each leg so stops and targets trigger near their level instead of
    jumping to the candle's extreme.

    Bullish candles are assumed to visit the low first and bearish ones the high first,
    the usual convention and roughly in line with the backtester's conservatism.
    """
    span = timedelta(minutes=minutes) - timedelta(seconds=1)
    n = 3 * steps_per_leg
    cum: dict[tuple[str, object], int] = {}
    events = []
    for b in bars.itertuples(index=False):
        anchors = [b.open, b.low, b.high, b.close] if b.close >= b.open else [b.open, b.high, b.low, b.close]
        path = [float(anchors[0])]
        for a, z in zip(anchors, anchors[1:]):
            path += [a + (z - a) * k / steps_per_leg for k in range(1, steps_per_leg + 1)]
        key = (b.symbol, b.session_date)
        start_cum = cum.get(key, 0)
        cum[key] = start_cum + int(b.volume)
        start = b.ts.to_pydatetime() if hasattr(b.ts, "to_pydatetime") else b.ts
        for i, price in enumerate(path):
            events.append(Tick(b.symbol, round(price, 4), start + span * i / n, start_cum + int(b.volume) * i // n))
    events.sort(key=lambda t: (t.ts, t.symbol))
    return iter(events)
