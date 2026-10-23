"""Read-only API for the dashboard: paper runs, trades, performance, signals, risk events, backtests.

`run` selects what to show: "live" (default) = every live-data paper run combined;
otherwise a specific run id (e.g. a replay).
"""

import math
import uuid
from datetime import date, datetime

from fastapi import APIRouter, HTTPException, Query

from app.config import settings
from app.db import connect
from app.market.calendar import IST, SESSION_CLOSE, SESSION_OPEN, UnknownHolidayYear, is_trading_day

router = APIRouter(tags=["dashboard"])


def _run_filter(run: str, alias: str = "t") -> tuple[str, dict]:
    if run == "live":
        return f"{alias}.run_id IN (SELECT id FROM paper_runs WHERE kind = 'live_data')", {}
    try:
        return f"{alias}.run_id = %(run_id)s", {"run_id": uuid.UUID(run)}
    except ValueError:
        raise HTTPException(status_code=400, detail="run must be 'live' or a run id")


def _f(v):
    return float(v) if v is not None else None


@router.get("/paper/runs")
def runs(limit: int = Query(50, le=500)):
    with connect() as conn:
        return conn.execute(
            """
            SELECT r.id, r.kind, r.strategy_key, r.strategy_version, r.params, r.symbols, r.timeframe, r.status,
                   r.replay_date, r.started_at, r.ended_at, r.last_heartbeat_at,
                   (SELECT count(*) FROM trades t WHERE t.run_id = r.id) AS trades,
                   (SELECT COALESCE(sum(net_pnl), 0) FROM trades t WHERE t.run_id = r.id) AS net_pnl
            FROM paper_runs r ORDER BY r.started_at DESC LIMIT %s
            """,
            (limit,),
        ).fetchall()


@router.get("/paper/overview")
def overview(run: str = "live"):
    where, params = _run_filter(run)
    pos_where, _ = _run_filter(run, "p")
    with connect() as conn:
        if run == "live":
            latest = conn.execute(
                "SELECT * FROM paper_runs WHERE kind = 'live_data' ORDER BY started_at DESC LIMIT 1").fetchone()
        else:
            latest = conn.execute("SELECT * FROM paper_runs WHERE id = %(run_id)s", params).fetchone()
            if latest is None:
                raise HTTPException(status_code=404, detail="run not found")
        now = datetime.now(IST)
        if run == "live":
            session_date = now.date()
        else:
            last = conn.execute(f"SELECT max(session_date) AS d FROM trades t WHERE {where}", params).fetchone()
            session_date = latest["replay_date"] or last["d"] or latest["started_at"].astimezone(IST).date()
        today = conn.execute(
            f"""
            SELECT count(*) AS trades, count(*) FILTER (WHERE net_pnl > 0) AS wins,
                   COALESCE(sum(net_pnl), 0) AS net, COALESCE(sum(gross_pnl), 0) AS gross,
                   COALESCE(sum(fees), 0) AS fees
            FROM trades t WHERE {where} AND t.session_date = %(d)s
            """,
            {**params, "d": session_date},
        ).fetchone()
        open_rows = conn.execute(
            f"""
            SELECT p.id, i.tradingsymbol AS symbol, p.side, p.quantity AS qty, p.average_entry_price AS entry,
                   p.stop_price AS stop, p.target_price AS target, p.opened_at, p.session_date
            FROM positions p JOIN instruments i ON i.id = p.instrument_id
            WHERE {pos_where} AND p.status = 'open' ORDER BY p.opened_at
            """,
            params,
        ).fetchall()
        process = conn.execute("SELECT status, detail, updated_at FROM service_status WHERE service = 'trader'").fetchone()
        kite = conn.execute(
            "SELECT user_id, expires_at FROM broker_sessions WHERE broker = 'kite' AND invalidated_at IS NULL "
            "AND expires_at > now() ORDER BY created_at DESC LIMIT 1"
        ).fetchone()

    heartbeat = (latest or {}).get("heartbeat") or {}
    prices = heartbeat.get("last_prices", {})
    positions = []
    open_trades = 0
    for p in open_rows:
        last = prices.get(p["symbol"])
        entry, qty = float(p["entry"]), p["qty"]
        unrealized = None
        if last is not None:
            unrealized = round((last - entry) * qty if p["side"] == "long" else (entry - last) * qty, 2)
        if p["session_date"] == session_date:
            open_trades += 1
        positions.append({**p, "last": last, "unrealized": unrealized})

    try:
        trading_day = is_trading_day(now.date())
    except UnknownHolidayYear:
        trading_day = None
    beat_at = (latest or {}).get("last_heartbeat_at")
    return {
        "run": latest and {
            "id": latest["id"], "kind": latest["kind"], "status": latest["status"],
            "strategy_key": latest["strategy_key"], "params": latest["params"], "symbols": latest["symbols"],
            "timeframe": latest["timeframe"], "started_at": latest["started_at"], "ended_at": latest["ended_at"],
            "last_heartbeat_at": beat_at,
            "heartbeat_age_s": round((now - beat_at).total_seconds(), 1) if beat_at else None,
            "data_ok": heartbeat.get("data_ok"), "feed_connected": heartbeat.get("feed_connected"),
            "feed_error": heartbeat.get("feed_error"), "max_tick_age_s": heartbeat.get("max_tick_age_s"),
        },
        "session_date": session_date,
        "today": {
            "trades": today["trades"] + open_trades, "closed": today["trades"], "wins": today["wins"],
            "net": _f(today["net"]), "gross": _f(today["gross"]), "fees": _f(today["fees"]),
            "unrealized": round(sum(p["unrealized"] or 0 for p in positions), 2),
        },
        "limits": {
            "capital": settings.starting_capital_inr, "max_trades_per_day": settings.max_trades_per_day,
            "max_daily_loss": settings.max_daily_loss_inr, "max_open_positions": settings.max_open_positions,
            "risk_per_trade": settings.risk_per_trade_inr,
        },
        "open_positions": positions,
        "trader_process": process and {
            "status": process["status"], "detail": process["detail"], "updated_at": process["updated_at"],
            "age_s": round((now - process["updated_at"]).total_seconds(), 1),
        },
        "kite": {"configured": settings.kite_configured, "logged_in": kite is not None,
                 "user_id": kite and kite["user_id"], "expires_at": kite and kite["expires_at"]},
        "market": {"trading_day": trading_day,
                   "open": bool(trading_day) and SESSION_OPEN <= now.time() < SESSION_CLOSE, "now": now},
        "execution_mode": settings.execution_mode,
    }


@router.get("/paper/trades")
def trades(run: str = "live", start: date | None = Query(None, alias="from"), end: date | None = Query(None, alias="to"),
           symbol: str | None = None, limit: int = Query(500, le=5000)):
    where, params = _run_filter(run)
    clauses = [where]
    if start:
        clauses.append("t.session_date >= %(start)s")
    if end:
        clauses.append("t.session_date <= %(end)s")
    if symbol:
        clauses.append("i.tradingsymbol = %(symbol)s")
    with connect() as conn:
        return conn.execute(
            f"""
            SELECT t.id, t.run_id, t.session_date, i.tradingsymbol AS symbol, t.side, t.quantity AS qty,
                   t.entry_time, t.entry_price, t.exit_time, t.exit_price, t.exit_reason, t.gross_pnl, t.fees,
                   t.slippage, t.net_pnl, t.initial_risk,
                   CASE WHEN t.initial_risk > 0 THEN t.net_pnl / t.initial_risk END AS r_multiple,
                   s.strategy_key, s.rationale
            FROM trades t JOIN instruments i ON i.id = t.instrument_id LEFT JOIN signals s ON s.id = t.signal_id
            WHERE {' AND '.join(clauses)}
            ORDER BY t.exit_time DESC NULLS FIRST LIMIT %(limit)s
            """,
            {**params, "start": start, "end": end, "symbol": symbol and symbol.upper(), "limit": limit},
        ).fetchall()


@router.get("/paper/performance")
def performance(run: str = "live", start: date | None = Query(None, alias="from"),
                end: date | None = Query(None, alias="to")):
    where, params = _run_filter(run)
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT t.session_date, t.net_pnl, t.gross_pnl, t.fees, t.initial_risk, t.side
            FROM trades t
            WHERE {where} AND (%(start)s::date IS NULL OR t.session_date >= %(start)s)
              AND (%(end)s::date IS NULL OR t.session_date <= %(end)s)
            ORDER BY t.exit_time
            """,
            {**params, "start": start, "end": end},
        ).fetchall()
    capital = settings.starting_capital_inr
    net = [float(r["net_pnl"]) for r in rows]
    wins = [x for x in net if x > 0]
    losses = [x for x in net if x <= 0]
    equity, peak, max_dd = capital, capital, 0.0
    for x in net:
        equity += x
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    days: dict[date, dict] = {}
    for r in rows:
        d = days.setdefault(r["session_date"], {"session_date": r["session_date"], "trades": 0, "wins": 0,
                                                "net": 0.0, "gross": 0.0, "fees": 0.0})
        d["trades"] += 1
        d["wins"] += float(r["net_pnl"]) > 0
        d["net"] += float(r["net_pnl"])
        d["gross"] += float(r["gross_pnl"])
        d["fees"] += float(r["fees"])
    daily, cum = [], 0.0
    for d in sorted(days):
        cum += days[d]["net"]
        daily.append({**{k: round(v, 2) if isinstance(v, float) else v for k, v in days[d].items()},
                      "equity": round(capital + cum, 2)})
    day_nets = [d["net"] for d in daily]
    mean = sum(day_nets) / len(day_nets) if day_nets else 0
    sd = math.sqrt(sum((x - mean) ** 2 for x in day_nets) / (len(day_nets) - 1)) if len(day_nets) > 1 else 0
    r_mults = [float(r["net_pnl"]) / float(r["initial_risk"]) for r in rows if r["initial_risk"]]
    return {
        "capital": capital,
        "summary": {
            "trades": len(net), "days": len(daily), "net_pnl": round(sum(net), 2),
            "gross_pnl": round(sum(float(r["gross_pnl"]) for r in rows), 2),
            "fees": round(sum(float(r["fees"]) for r in rows), 2),
            "win_rate": round(len(wins) / len(net), 3) if net else None,
            "profit_factor": round(sum(wins) / -sum(losses), 3) if losses and sum(losses) < 0 else None,
            "avg_trade": round(sum(net) / len(net), 2) if net else None,
            "avg_r": round(sum(r_mults) / len(r_mults), 3) if r_mults else None,
            "max_drawdown": round(max_dd, 2),
            "return_pct": round(sum(net) / capital * 100, 2),
            "daily_sharpe": round(mean / sd * math.sqrt(252), 2) if sd else None,
            "best_day": max(day_nets, default=None), "worst_day": min(day_nets, default=None),
            "long_trades": sum(1 for r in rows if r["side"] == "long"),
            "short_trades": sum(1 for r in rows if r["side"] == "short"),
        },
        "daily": daily,
    }


@router.get("/paper/signals")
def signals(run: str = "live", day: date | None = Query(None, alias="date"), limit: int = Query(200, le=2000)):
    where, params = _run_filter(run, "s")
    with connect() as conn:
        return conn.execute(
            f"""
            SELECT s.id, s.created_at, s.session_date, i.tradingsymbol AS symbol, s.side, s.strategy_key,
                   s.signal_type, s.entry_reference, s.stop_reference, s.score, s.status, s.decision_reason,
                   s.rationale
            FROM signals s JOIN instruments i ON i.id = s.instrument_id
            WHERE {where} AND (%(day)s::date IS NULL OR s.session_date = %(day)s)
            ORDER BY s.created_at DESC LIMIT %(limit)s
            """,
            {**params, "day": day, "limit": limit},
        ).fetchall()


@router.get("/paper/risk-events")
def risk_events(run: str = "live", limit: int = Query(100, le=1000)):
    where, params = _run_filter(run, "e")
    with connect() as conn:
        return conn.execute(
            f"SELECT e.id, e.created_at, e.session_date, e.severity, e.rule_key, e.message, e.context "
            f"FROM risk_events e WHERE {where} ORDER BY e.created_at DESC LIMIT %(limit)s",
            {**params, "limit": limit},
        ).fetchall()


@router.get("/backtests")
def backtests(limit: int = Query(100, le=1000)):
    with connect() as conn:
        return conn.execute(
            "SELECT id, strategy_key, strategy_version, parameters, start_date, end_date, initial_capital, status, "
            "metrics, created_at FROM backtests ORDER BY created_at DESC LIMIT %s",
            (limit,),
        ).fetchall()


@router.get("/backtests/{backtest_id}")
def backtest_detail(backtest_id: uuid.UUID):
    with connect() as conn:
        bt = conn.execute("SELECT * FROM backtests WHERE id = %s", (backtest_id,)).fetchone()
        if bt is None:
            raise HTTPException(status_code=404, detail="backtest not found")
        bt["trades"] = conn.execute(
            """
            SELECT b.session_date, i.tradingsymbol AS symbol, b.side, b.quantity AS qty, b.entry_time,
                   b.entry_price, b.exit_time, b.exit_price, b.exit_reason, b.gross_pnl, b.fees, b.net_pnl
            FROM backtest_trades b LEFT JOIN instruments i ON i.id = b.instrument_id
            WHERE b.backtest_id = %s ORDER BY b.entry_time
            """,
            (backtest_id,),
        ).fetchall()
    return bt
