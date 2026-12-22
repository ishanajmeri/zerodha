"""Persistence for paper-trading runs. Every write is its own short transaction, so
a crash loses at most the in-flight action and the database stays the source of truth
for recovery."""

import uuid
from dataclasses import asdict
from datetime import date, datetime, time
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from app.config import settings
from app.db import connect


def _json(value: Any) -> Jsonb:
    def conv(v):
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [conv(x) for x in v]
        if isinstance(v, (date, datetime, time)):
            return v.isoformat()
        if isinstance(v, uuid.UUID):
            return str(v)
        if isinstance(v, float) and v != v:
            return None
        return v

    return Jsonb(conv(value))


_INSERT_BARS = """
    INSERT INTO candles (instrument_id, timeframe, candle_start, open, high, low, close, volume, source, is_complete)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
    ON CONFLICT (instrument_id, timeframe, candle_start) DO NOTHING
"""


class PaperStore:
    def __init__(self, run_id: uuid.UUID | None = None):
        self.run_id = run_id
        self._bars_conn: psycopg.Connection | None = None

    # --- runs ---------------------------------------------------------------
    def create_run(self, kind: str, strategy: dict, symbols: list[str], timeframe: str, risk, replay_date=None,
                   share_capital_with: tuple[str, ...] = ()) -> uuid.UUID:
        """`share_capital_with`: strategies whose capital this trader borrows (it owns none of its own)."""
        self.run_id = uuid.uuid4()
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO paper_runs (id, kind, strategy_key, strategy_version, params, symbols, timeframe, risk,
                                        replay_date, status)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'running')
                """,
                (self.run_id, kind, strategy["key"], strategy["version"], _json(strategy["params"]), symbols,
                 timeframe, _json({**asdict(risk), "share_capital_with": list(share_capital_with)}), replay_date),
            )
        return self.run_id

    def heartbeat(self, status: str, payload: dict) -> None:
        with connect() as conn:
            conn.execute(
                "UPDATE paper_runs SET status = %s, heartbeat = %s, last_heartbeat_at = now() WHERE id = %s",
                (status, _json(payload), self.run_id),
            )

    def finish_run(self, status: str) -> None:
        with connect() as conn:
            conn.execute("UPDATE paper_runs SET status = %s, ended_at = now() WHERE id = %s", (status, self.run_id))

    # --- signals ------------------------------------------------------------
    def insert_signal(self, instrument_id: int, strategy: dict, session_date: date, side: str, timeframe: str,
                      entry_reference: float, stop: float, score: float, rationale: dict, created_at: datetime,
                      status: str, decision_reason: str | None) -> uuid.UUID:
        signal_id = uuid.uuid4()
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO signals (id, run_id, instrument_id, strategy_key, strategy_version, session_date, side,
                                     signal_type, timeframe, entry_reference, stop_reference, score, rationale,
                                     status, decision_reason, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (signal_id, self.run_id, instrument_id, strategy["key"], strategy["version"], session_date, side,
                 rationale.get("trigger", strategy["key"]), timeframe, entry_reference, stop, score, _json(rationale),
                 status, decision_reason, created_at),
            )
        return signal_id

    def set_signal_status(self, signal_id: uuid.UUID, status: str, reason: str | None = None) -> None:
        with connect() as conn:
            conn.execute("UPDATE signals SET status = %s, decision_reason = COALESCE(%s, decision_reason) WHERE id = %s",
                         (status, reason, signal_id))

    # --- orders -------------------------------------------------------------
    def create_order(self, order, mode: str, ts: datetime) -> uuid.UUID | None:
        order_id = uuid.uuid4()
        with connect() as conn:
            row = conn.execute(
                """
                INSERT INTO orders (id, run_id, signal_id, instrument_id, mode, side, position_side, order_type,
                                    quantity, limit_price, status, idempotency_key, requested_at, updated_at, metadata)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'created', %s, %s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING id
                """,
                (order_id, self.run_id, order.signal_id, order.instrument_id, mode, order.side, order.position_side,
                 order.order_type, order.qty, order.limit_price, order.idempotency_key, ts, ts,
                 _json({"purpose": order.purpose, "reference_price": order.reference_price, **order.metadata})),
            ).fetchone()
            if row is None:
                return None
            self._event(conn, order_id, "created", {}, ts)
        return order_id

    def _event(self, conn, order_id, event_type: str, payload: dict, ts: datetime) -> None:
        conn.execute("INSERT INTO order_events (order_id, event_type, event_time, payload) VALUES (%s, %s, %s, %s)",
                     (order_id, event_type, ts, _json(payload)))

    def order_event(self, order_id, event_type: str, payload: dict, ts: datetime) -> None:
        with connect() as conn:
            conn.execute("UPDATE orders SET status = %s, updated_at = %s WHERE id = %s",
                         ("submitted" if event_type == "submitted" else "open", ts, order_id))
            self._event(conn, order_id, event_type, payload, ts)

    def order_filled(self, order_id, fill) -> None:
        with connect() as conn:
            conn.execute(
                "UPDATE orders SET status = 'filled', filled_price = %s, filled_at = %s, fees = %s, updated_at = %s "
                "WHERE id = %s",
                (fill.price, fill.ts, fill.fees, fill.ts, order_id),
            )
            self._event(conn, order_id, "filled", {"price": fill.price, "qty": fill.qty, "fees": fill.fees,
                                                   "slippage": fill.slippage}, fill.ts)

    def order_rejected(self, order_id, reason: str, ts: datetime) -> None:
        with connect() as conn:
            conn.execute("UPDATE orders SET status = 'rejected', updated_at = %s WHERE id = %s", (ts, order_id))
            self._event(conn, order_id, "rejected", {"reason": reason}, ts)

    # --- positions & trades ---------------------------------------------------
    def open_position(self, p) -> uuid.UUID:
        position_id = uuid.uuid4()
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO positions (id, run_id, signal_id, instrument_id, session_date, mode, side, quantity,
                                       average_entry_price, stop_price, target_price, status, opened_at,
                                       initial_risk, metadata)
                VALUES (%s, %s, %s, %s, %s, 'paper', %s, %s, %s, %s, %s, 'open', %s, %s, %s)
                """,
                (position_id, self.run_id, p.signal_id, p.instrument_id, p.session_date, p.side, p.qty,
                 p.entry_price, p.stop, p.target, p.entry_time, p.initial_risk,
                 _json({"symbol": p.symbol, "entry_fees": p.entry_fees, "entry_slippage": p.slippage})),
            )
        return position_id

    def update_stop(self, position_id: uuid.UUID, stop: float) -> None:
        with connect() as conn:
            conn.execute("UPDATE positions SET stop_price = %s WHERE id = %s AND status = 'open'", (stop, position_id))

    def close_position(self, p, exit_price: float, exit_time: datetime, reason: str, gross: float, fees: float,
                       slippage: float, net: float) -> None:
        with connect() as conn, conn.transaction():
            conn.execute(
                """
                UPDATE positions SET status = 'closed', closed_at = %s, realized_pnl = %s, unrealized_pnl = 0,
                       metadata = metadata || %s
                WHERE id = %s
                """,
                (exit_time, net, _json({"exit_reason": reason, "exit_price": exit_price}), p.position_id),
            )
            conn.execute(
                """
                INSERT INTO trades (id, run_id, position_id, signal_id, instrument_id, session_date, mode, side,
                                    quantity, entry_price, exit_price, gross_pnl, fees, slippage, net_pnl,
                                    entry_time, exit_time, exit_reason, initial_risk, metadata)
                VALUES (%s, %s, %s, %s, %s, %s, 'paper', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (uuid.uuid4(), self.run_id, p.position_id, p.signal_id, p.instrument_id, p.session_date, p.side, p.qty,
                 p.entry_price, exit_price, gross, fees, slippage, net, p.entry_time, exit_time, reason,
                 p.initial_risk, _json({"symbol": p.symbol, "stop": p.stop, "target": p.target})),
            )

    # --- events -------------------------------------------------------------
    def risk_event(self, session_date: date, severity: str, rule_key: str, message: str, context: dict,
                   ts: datetime | None = None) -> None:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO risk_events (run_id, session_date, severity, rule_key, message, context, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, COALESCE(%s, now()))
                """,
                (self.run_id, session_date, severity, rule_key, message, _json(context), ts),
            )

    def system_event(self, component: str, event_type: str, severity: str, message: str, payload: dict) -> None:
        with connect() as conn:
            conn.execute(
                "INSERT INTO system_events (component, event_type, severity, message, payload) VALUES (%s, %s, %s, %s, %s)",
                (component, event_type, severity, message, _json({"run_id": self.run_id, **payload})),
            )

    @staticmethod
    def service_status(service: str, status: str, detail: dict) -> None:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO service_status (service, status, detail, updated_at) VALUES (%s, %s, %s, now())
                ON CONFLICT (service) DO UPDATE SET status = EXCLUDED.status, detail = EXCLUDED.detail,
                                                    updated_at = now()
                """,
                (service, status, _json(detail)),
            )

    def save_bars(self, instrument_id: int, timeframe: str, bars: list, source: str) -> None:
        """Bars arrive for hundreds of stocks at every candle close: one long-lived autocommit connection
        instead of a new one per call (connecting is ~5 ms, which stalled the trader's loop for seconds)."""
        if not bars:
            return
        rows = [(instrument_id, timeframe, b.ts, b.open, b.high, b.low, b.close, b.volume, source) for b in bars]
        for attempt in (1, 2):
            try:
                if self._bars_conn is None or self._bars_conn.closed:
                    self._bars_conn = psycopg.connect(settings.psycopg_dsn, autocommit=True)
                with self._bars_conn.cursor() as cur:
                    cur.executemany(_INSERT_BARS, rows)
                return
            except psycopg.OperationalError:
                self._bars_conn = None  # dropped connection (e.g. after the host slept): reconnect once
                if attempt == 2:
                    raise

    # --- recovery -------------------------------------------------------------
    def live_state(self, session_date: date, strategy_key: str) -> dict:
        """Open positions and today's counters across this strategy's live-data runs, for crash recovery.
        Another strategy's trader (a separate process with its own limits) keeps its own."""
        with connect() as conn:
            positions = conn.execute(
                """
                SELECT p.*, i.tradingsymbol AS symbol
                FROM positions p JOIN paper_runs r ON r.id = p.run_id JOIN instruments i ON i.id = p.instrument_id
                WHERE r.kind = 'live_data' AND r.strategy_key = %s AND p.status = 'open'
                """,
                (strategy_key,),
            ).fetchall()
            day = conn.execute(
                """
                SELECT count(*) AS trades, COALESCE(sum(t.net_pnl), 0) AS net
                FROM trades t JOIN paper_runs r ON r.id = t.run_id
                WHERE r.kind = 'live_data' AND r.strategy_key = %s AND t.session_date = %s
                """,
                (strategy_key, session_date),
            ).fetchone()
        return {"positions": positions, "closed_trades": day["trades"], "net": float(day["net"])}

    def strategies_with_positions(self, session_date: date, strategy_keys) -> set[str]:
        """Which of these strategies' live-data traders have an active position on `session_date`, or have an
        entry approved and waiting to fill (the capital is spoken for from the moment the signal is approved)."""
        keys = list(strategy_keys)
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT r.strategy_key
                FROM positions p JOIN paper_runs r ON r.id = p.run_id
                WHERE r.kind = 'live_data' AND r.strategy_key = ANY(%s) AND p.session_date = %s
                      AND p.status IN ('open', 'closing')
                UNION
                SELECT DISTINCT r.strategy_key
                FROM signals s JOIN paper_runs r ON r.id = s.run_id
                WHERE r.kind = 'live_data' AND r.strategy_key = ANY(%s) AND s.session_date = %s
                      AND s.status = 'approved'
                """,
                (keys, session_date, keys, session_date),
            ).fetchall()
        return {r["strategy_key"] for r in rows}

    def account_net(self, strategy_keys, since: date, before: date) -> float:
        """Net P&L of the closed live-data trades of these strategies with since <= session_date < before."""
        with connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(sum(t.net_pnl), 0) AS net
                FROM trades t JOIN paper_runs r ON r.id = t.run_id
                WHERE r.kind = 'live_data' AND r.strategy_key = ANY(%s) AND t.session_date >= %s
                  AND t.session_date < %s
                """,
                (list(strategy_keys), since, before),
            ).fetchone()
        return float(row["net"])

    def exit_requests(self, position_ids) -> dict[uuid.UUID, float | None]:
        """Which of these open positions the user has asked, from the dashboard, to close: id -> limit price
        (None = at market)."""
        ids = [i for i in position_ids if i is not None]
        if not ids:
            return {}
        with connect() as conn:
            rows = conn.execute(
                "SELECT id, exit_limit_price FROM positions "
                "WHERE id = ANY(%s) AND status = 'open' AND exit_requested_at IS NOT NULL",
                (ids,),
            ).fetchall()
        return {r["id"]: (float(r["exit_limit_price"]) if r["exit_limit_price"] is not None else None) for r in rows}

    def adopt_position(self, position_id: uuid.UUID) -> None:
        """Move a recovered open position to this run so it is managed and closed here."""
        with connect() as conn:
            conn.execute("UPDATE positions SET run_id = %s WHERE id = %s", (self.run_id, position_id))
