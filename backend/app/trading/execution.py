"""Execution adapters and the single order gateway.

Strategies and the session never talk to an adapter directly; every order goes
through OrderManager, which records it (idempotency key, lifecycle events) before
and after the adapter acts. Paper and live adapters share this interface, so the
live executor can later replace the paper one without touching session logic.
"""

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.config import settings
from app.research.costs import CostModel


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    instrument_id: int
    side: str  # "buy" | "sell"
    position_side: str  # "long" | "short"
    qty: int
    order_type: str  # "market" | "limit"
    reference_price: float  # last traded price when the order was decided
    idempotency_key: str
    purpose: str  # "entry" | "exit"
    limit_price: float | None = None
    signal_id: uuid.UUID | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Fill:
    price: float
    qty: int
    fees: float
    slippage: float
    ts: datetime


class ExecutionAdapter(ABC):
    mode: str

    @abstractmethod
    def execute(self, order: OrderRequest, ts: datetime) -> Fill: ...


class PaperExecutor(ExecutionAdapter):
    """Fills immediately: market orders at the reference price plus adverse slippage,
    limit orders at their limit (the caller only sends them once price has traded through)."""

    mode = "paper"

    def __init__(self, costs: CostModel | None = None):
        self.costs = costs or CostModel()

    def execute(self, order: OrderRequest, ts: datetime) -> Fill:
        if order.order_type == "limit":
            price = order.limit_price
        else:
            price = self.costs.slipped(order.side, order.reference_price)
        return Fill(
            price=price,
            qty=order.qty,
            fees=self.costs.order_charges(order.side, price, order.qty),
            slippage=abs(price - order.reference_price) * order.qty if order.order_type == "market" else 0.0,
            ts=ts,
        )


class LiveExecutionDisabled(RuntimeError):
    pass


class LiveExecutor(ExecutionAdapter):
    """Placeholder for real Kite orders. Construction fails while V1 safety settings hold.

    Before implementing, re-verify and handle: Kite order semantics and rate limits,
    static-IP whitelisting for order APIs, market-protection parameters for market/SL-M
    orders, MIS product and auto square-off times, partial fills, order postbacks,
    reconciliation of 'unknown' orders after timeouts (never blind retries), and
    per-instrument intraday short eligibility.
    """

    mode = "live"

    def __init__(self, *args, **kwargs):
        if settings.execution_mode != "live" or not settings.live_trading_enabled:
            raise LiveExecutionDisabled("Live execution is disabled (EXECUTION_MODE=paper)")
        raise LiveExecutionDisabled("Live execution is not implemented in V1")

    def execute(self, order: OrderRequest, ts: datetime) -> Fill:  # pragma: no cover
        raise LiveExecutionDisabled("Live execution is not implemented in V1")


def build_executor(costs: CostModel | None = None) -> ExecutionAdapter:
    if settings.execution_mode == "paper":
        return PaperExecutor(costs)
    return LiveExecutor()


class OrderManager:
    """The only path from a decision to an execution adapter."""

    def __init__(self, adapter: ExecutionAdapter, store):
        self.adapter = adapter
        self.store = store

    def submit(self, order: OrderRequest, ts: datetime) -> Fill:
        order_id = self.store.create_order(order, self.adapter.mode, ts)
        if order_id is None:
            # Same idempotency key already recorded: never resubmit blindly.
            raise DuplicateOrder(order.idempotency_key)
        self.store.order_event(order_id, "submitted", {"reference_price": order.reference_price}, ts)
        try:
            fill = self.adapter.execute(order, ts)
        except Exception as e:
            self.store.order_rejected(order_id, str(e), ts)
            raise
        self.store.order_filled(order_id, fill)
        return fill


class DuplicateOrder(RuntimeError):
    pass
