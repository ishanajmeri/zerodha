"""In-memory stand-in for PaperStore, for session tests that don't need PostgreSQL."""

import uuid


class MemoryStore:
    def __init__(self):
        self.run_id = uuid.uuid4()
        self.signals: dict[uuid.UUID, dict] = {}
        self.orders: dict[str, dict] = {}
        self.order_events: list[tuple] = []
        self.positions: dict[uuid.UUID, object] = {}
        self.trades: list[dict] = []
        self.risk_events: list[dict] = []
        self.adopted: list = []
        self.stop_updates: list = []
        self.exit_requested: dict = {}  # position id -> limit price (None = market) the user asked to close at
        self.other_traders_in: set[str] = set()  # strategy keys whose traders opened a position today
        self.account_trades: list[tuple] = []  # (strategy_key, session_date, net) of other live trades

    def account_net(self, strategy_keys, since, before):
        return sum(n for k, d, n in self.account_trades if k in set(strategy_keys) and since <= d < before)

    def insert_signal(self, instrument_id, strategy, session_date, side, timeframe, entry_reference, stop, score,
                      rationale, created_at, status, decision_reason):
        sid = uuid.uuid4()
        self.signals[sid] = {"side": side, "status": status, "reason": decision_reason, "stop": stop,
                             "created_at": created_at, "rationale": rationale}
        return sid

    def strategies_with_positions(self, session_date, strategy_keys):
        return self.other_traders_in & set(strategy_keys)

    def set_signal_status(self, signal_id, status, reason=None):
        self.signals[signal_id]["status"] = status
        if reason:
            self.signals[signal_id]["reason"] = reason

    def create_order(self, order, mode, ts):
        if order.idempotency_key in self.orders:
            return None
        oid = uuid.uuid4()
        self.orders[order.idempotency_key] = {"id": oid, "order": order, "status": "created"}
        return oid

    def order_event(self, order_id, event_type, payload, ts):
        self.order_events.append((order_id, event_type))

    def order_filled(self, order_id, fill):
        self.order_events.append((order_id, "filled", fill.price))

    def order_rejected(self, order_id, reason, ts):
        self.order_events.append((order_id, "rejected", reason))

    def open_position(self, p):
        pid = uuid.uuid4()
        self.positions[pid] = p
        return pid

    def close_position(self, p, exit_price, exit_time, reason, gross, fees, slippage, net):
        self.trades.append({"symbol": p.symbol, "side": p.side, "qty": p.qty, "entry": p.entry_price,
                            "exit": exit_price, "reason": reason, "gross": gross, "fees": fees, "net": net,
                            "exit_time": exit_time})

    def risk_event(self, session_date, severity, rule_key, message, context, ts=None):
        self.risk_events.append({"rule": rule_key, "severity": severity, "message": message})

    def update_stop(self, position_id, stop):
        self.stop_updates.append((position_id, stop))

    def exit_requests(self, position_ids):
        return {i: v for i, v in self.exit_requested.items() if i in set(position_ids)}

    def adopt_position(self, position_id):
        self.adopted.append(position_id)
