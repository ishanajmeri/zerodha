"""Strategy interface.

A strategy sees one completed bar at a time (with causal features already attached)
and may return a Signal. It never sizes, fills or places anything: the backtester
or paper executor decides whether and how a signal becomes a position. Entries are
filled at the next bar's open, so a signal can't trade on the bar that produced it.
"""

import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar


def is_missing(*values) -> bool:
    return any(v is None or (isinstance(v, float) and math.isnan(v)) for v in values)


@dataclass(frozen=True)
class PositionView:
    side: str
    entry_price: float
    stop: float
    risk_per_share: float  # entry distance to the initial stop
    bars_held: int


EXIT = "exit"  # returned by Strategy.manage to close at the next opportunity


def profit_lock_stop(position: PositionView, close: float, state: dict, breakeven_trigger_pct: float | None,
                     breakeven_offset_pct: float, giveback_trigger_pct: float | None, giveback_pct: float):
    """The stop that locks in profit, or None: once a bar closes breakeven_trigger_pct in profit, entry +
    breakeven_offset_pct; once one closes giveback_trigger_pct in profit, all but giveback_pct of the best
    close's gain. Keeps the best gain in `state` (per symbol and session)."""
    long = position.side == "long"
    entry = position.entry_price
    gain = (close / entry - 1) * 100 * (1 if long else -1)
    if position.bars_held == 1:
        state.pop("best_gain", None)  # a previous position in this symbol today
    best = state["best_gain"] = max(state.get("best_gain", gain), gain)
    keep = None  # % gain the stop locks in
    if breakeven_trigger_pct is not None and gain >= breakeven_trigger_pct:
        keep = breakeven_offset_pct
    if giveback_trigger_pct is not None and best >= giveback_trigger_pct:
        keep = max(keep or 0.0, best * (1 - giveback_pct / 100))
    if keep is None:
        return None
    return entry * (1 + keep / 100) if long else entry * (1 - keep / 100)


@dataclass(frozen=True)
class Signal:
    side: str  # "long" | "short"
    stop: float
    # Reward multiple of the initial risk, resolved against the actual fill price.
    target_r: float | None
    score: float = 0.0
    reason: dict[str, Any] = field(default_factory=dict)
    # Enter with a limit order instead of at market: a short fills only if price trades at or above it,
    # a long only at or below it, during the next bar; otherwise the signal lapses.
    limit_price: float | None = None


class Strategy(ABC):
    key: ClassVar[str]
    version: ClassVar[str]
    defaults: ClassVar[dict[str, Any]]
    # False: bars carry only OHLCV, bar_index and the session context (gap, drift, rvol, ...), so the
    # paper session can skip the EMA/RSI/ATR/VWAP/opening-range pass over the full history on every bar.
    uses_indicators: ClassVar[bool] = True
    # True: the screener may only pick stocks that announced an order win since the last close; the trader
    # fetches that list from NSE (app.market.news) and trades nothing without it.
    needs_order_wins: ClassVar[bool] = False

    def __init__(self, **params: Any):
        unknown = set(params) - set(self.defaults)
        if unknown:
            raise ValueError(f"{self.key}: unknown parameters {sorted(unknown)}")
        self.params = {**self.defaults, **params}

    def feature_params(self) -> dict[str, Any]:
        """Arguments for indicators.add_features that this strategy needs."""
        return {}

    @abstractmethod
    def on_bar(self, bar: Any, session_state: dict) -> Signal | None:
        """`bar` is a namedtuple row; `session_state` is per symbol+session scratch space."""

    def manage(self, bar: Any, position: PositionView, session_state: dict) -> float | str | None:
        """Called on each completed bar while a position is open. Return a new stop (only a tighter
        one is applied), EXIT to close at the next price, or None to leave the position alone."""
        return None

    def describe(self) -> dict[str, Any]:
        return {"key": self.key, "version": self.version, "params": self.params}
