"""Read-only API for the dashboard: paper runs, trades, performance, signals, risk events, backtests.

`run` selects what to show: "live" (default) = every live-data paper run combined;
otherwise a specific run id (e.g. a replay).
"""

import logging
import math
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel

from app.config import settings
from app.db import connect
from app.market.calendar import IST, SESSION_CLOSE, SESSION_OPEN, UnknownHolidayYear, is_trading_day
from app.research import day_range
from app.research.data import load_bars

router = APIRouter(tags=["dashboard"])
log = logging.getLogger(__name__)


def _run_filter(run: str, alias: str = "t") -> tuple[str, dict]:
    if run == "live":
        return f"{alias}.run_id IN (SELECT id FROM paper_runs WHERE kind = 'live_data')", {}
    try:
        return f"{alias}.run_id = %(run_id)s", {"run_id": uuid.UUID(run)}
    except ValueError:
        raise HTTPException(status_code=400, detail="run must be 'live' or a run id")


def _f(v):
    return float(v) if v is not None else None


def _strategy_limits(conn) -> list[dict]:
    """Each strategy's risk limits, from its latest live run of the past week: with one trader per strategy,
    the account's limits are their sum."""
    rows = conn.execute(
        """
        SELECT DISTINCT ON (strategy_key) strategy_key, risk FROM paper_runs
        WHERE kind = 'live_data' AND started_at > now() - interval '7 days'
        ORDER BY strategy_key, started_at DESC
        """
    ).fetchall()
    from app.strategies import STRATEGIES

    rows = [r for r in rows if r["strategy_key"] in STRATEGIES]  # a removed strategy's last runs don't count
    return [{"strategy_key": r["strategy_key"], "capital": r["risk"].get("capital"),
             "risk_per_trade": r["risk"].get("risk_per_trade"), "max_daily_loss": r["risk"].get("max_daily_loss"),
             "max_trades_per_day": r["risk"].get("max_trades_per_day"),
             "max_open_positions": r["risk"].get("max_open_positions"),
             "force_exit_by": r["risk"].get("force_exit_by"),
             "borrows_capital": bool(r["risk"].get("share_capital_with"))} for r in rows]


def _account_limits(per_strategy: list[dict]) -> dict:
    if not per_strategy:
        return {"capital": settings.starting_capital_inr, "max_trades_per_day": settings.max_trades_per_day,
                "max_daily_loss": settings.max_daily_loss_inr, "max_open_positions": settings.max_open_positions,
                "risk_per_trade": settings.risk_per_trade_inr}
    total = lambda k: sum(s[k] or 0 for s in per_strategy)  # noqa: E731
    # A trader that borrows other traders' capital (drift_late) adds no money to the account.
    capital = sum(s["capital"] or 0 for s in per_strategy if not s.get("borrows_capital"))
    return {"capital": capital, "max_trades_per_day": total("max_trades_per_day"),
            "max_daily_loss": total("max_daily_loss"), "max_open_positions": total("max_open_positions"),
            "risk_per_trade": max(s["risk_per_trade"] or 0 for s in per_strategy)}


def _account_net(conn, since: date, before: date | None = None) -> float:
    """Net P&L of the account's closed live trades with since <= session_date (< before)."""
    row = conn.execute(
        """
        SELECT COALESCE(sum(t.net_pnl), 0) AS net FROM trades t JOIN paper_runs r ON r.id = t.run_id
        WHERE r.kind = 'live_data' AND r.strategy_key = ANY(%s) AND t.session_date >= %s
          AND (%s::date IS NULL OR t.session_date < %s)
        """,
        (settings.trading_account_strategies_list, since, before, before),
    ).fetchone()
    return float(row["net"])


def _account(conn, today: date) -> dict | None:
    """The compounding account (TRADING_COMPOUND_SINCE): its starting equity, P&L since then and today's sizing."""
    since = settings.trading_compound_since
    if not since:
        return None
    start = settings.trading_account_capital_inr
    sized_for = settings.trading_account_sized_for_inr or start
    net = _account_net(conn, since)
    before_today = _account_net(conn, since, today)
    return {"since": since, "start_capital": start, "sized_for": sized_for, "net": round(net, 2),
            "equity": round(start + net, 2), "equity_today_open": round(start + before_today, 2),
            "scale_today": round(max(start + before_today, 0) / sized_for, 4)}


def _run_status(run: dict, now: datetime) -> dict:
    heartbeat = run.get("heartbeat") or {}
    beat_at = run.get("last_heartbeat_at")
    return {
        "id": run["id"], "kind": run["kind"], "status": run["status"],
        "strategy_key": run["strategy_key"], "params": run["params"], "symbols": run["symbols"],
        "timeframe": run["timeframe"], "started_at": run["started_at"], "ended_at": run["ended_at"],
        "last_heartbeat_at": beat_at,
        "heartbeat_age_s": round((now - beat_at).total_seconds(), 1) if beat_at else None,
        "data_ok": heartbeat.get("data_ok"), "feed_connected": heartbeat.get("feed_connected"),
        "feed_error": heartbeat.get("feed_error"), "max_tick_age_s": heartbeat.get("max_tick_age_s"),
    }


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
                   p.stop_price AS stop, p.target_price AS target, p.opened_at, p.session_date,
                   (SELECT r.strategy_key FROM paper_runs r WHERE r.id = p.run_id) AS strategy_key
            FROM positions p JOIN instruments i ON i.id = p.instrument_id
            WHERE {pos_where} AND p.status = 'open' ORDER BY p.opened_at
            """,
            params,
        ).fetchall()
        process = conn.execute("SELECT status, detail, updated_at FROM service_status WHERE service = 'trader'").fetchone()
        processes = conn.execute(
            "SELECT service, status, detail, updated_at FROM service_status "
            "WHERE service = 'trader' OR service LIKE 'trader-%' ORDER BY service").fetchall()
        # The latest live run of each strategy (one trader process per strategy).
        strategy_runs = [] if run != "live" else conn.execute(
            "SELECT DISTINCT ON (strategy_key) * FROM paper_runs WHERE kind = 'live_data' "
            "AND started_at > now() - interval '7 days' ORDER BY strategy_key, started_at DESC").fetchall()
        per_strategy = _strategy_limits(conn)
        account = _account(conn, now.date()) if run == "live" else None
        kite = conn.execute(
            "SELECT user_id, expires_at FROM broker_sessions WHERE broker = 'kite' AND invalidated_at IS NULL "
            "AND expires_at > now() ORDER BY created_at DESC LIMIT 1"
        ).fetchone()

    heartbeat = (latest or {}).get("heartbeat") or {}
    prices = dict(heartbeat.get("last_prices") or {})
    for r in strategy_runs:  # last prices from every trader, for the unrealized P&L of each one's positions
        for sym, px in ((r.get("heartbeat") or {}).get("last_prices") or {}).items():
            prices.setdefault(sym, px)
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
    return {
        "run": latest and _run_status(latest, now),
        "strategy_runs": [_run_status(r, now) for r in strategy_runs],
        "session_date": session_date,
        "today": {
            "trades": today["trades"] + open_trades, "closed": today["trades"], "wins": today["wins"],
            "net": _f(today["net"]), "gross": _f(today["gross"]), "fees": _f(today["fees"]),
            "unrealized": round(sum(p["unrealized"] or 0 for p in positions), 2),
        },
        "limits": _account_limits(per_strategy),
        "account": account,
        "strategy_limits": per_strategy,
        "open_positions": positions,
        "trader_process": process and {
            "status": process["status"], "detail": process["detail"], "updated_at": process["updated_at"],
            "age_s": round((now - process["updated_at"]).total_seconds(), 1),
        },
        "trader_processes": [{
            "service": p["service"], "status": p["status"], "detail": p["detail"], "updated_at": p["updated_at"],
            "age_s": round((now - p["updated_at"]).total_seconds(), 1),
        } for p in processes],
        "kite": {"configured": settings.kite_configured, "logged_in": kite is not None,
                 "user_id": kite and kite["user_id"], "expires_at": kite and kite["expires_at"]},
        "market": {"trading_day": trading_day,
                   "open": bool(trading_day) and SESSION_OPEN <= now.time() < SESSION_CLOSE, "now": now},
        "execution_mode": settings.execution_mode,
    }


LIMIT_BAND_PCT = 20.0  # a limit exit further than this from the last price is almost certainly a typo


def _live_last_prices(conn) -> dict[str, dict]:
    """Each live trader's latest heartbeat (its last traded prices), by strategy key."""
    runs = conn.execute(
        "SELECT DISTINCT ON (strategy_key) strategy_key, heartbeat, last_heartbeat_at FROM paper_runs "
        "WHERE kind = 'live_data' ORDER BY strategy_key, started_at DESC").fetchall()
    return {r["strategy_key"]: r for r in runs}


def _last_price(beats: dict, strategy_key: str, symbol: str) -> float | None:
    return (((beats.get(strategy_key) or {}).get("heartbeat") or {}).get("last_prices") or {}).get(symbol)


# position id -> (computed at, estimate or None). An estimate never changes once its entry's bars are in, so it is
# kept for good; a failure (or one computed in the first seconds after the fill) is retried after a minute.
_DAY_RANGE: dict = {}
_DAY_RANGE_RETRY_S = 60


_DAY_RANGE_MAX_NEW = 100  # per request: a long trade list fills in over a few refreshes


def _day_range_cached(key) -> tuple[bool, dict | None]:
    hit = _DAY_RANGE.get(key)
    if hit and (hit[1] is not None or time.monotonic() - hit[0] < _DAY_RANGE_RETRY_S):
        return True, hit[1]
    return False, None


def _position_day_range(p: dict) -> dict | None:
    """The day-range estimate (app.research.day_range) for a position, as of its entry: P50 / P75 of the
    day high for a long, of the day low for a short, and the chance of a new high (low) after the entry.
    From the year of 5m candles before the entry day plus that day's bars that closed before the entry.
    `p` needs id (the position id), symbol, side, entry, opened_at and session_date."""
    cached, value = _day_range_cached(p["id"])
    if cached:
        return value
    result = None
    try:
        entry = p["opened_at"].astimezone(IST)
        cutoff = entry.hour * 60 + entry.minute - entry.minute % 5  # bars that closed before the entry
        day = p["session_date"]
        bars = day_range.frame(load_bars([p["symbol"]], "5m", day - timedelta(days=400), day))
        hist = bars[bars["day"] < day]
        days = sorted(hist["day"].unique())[-250:]
        if len(days) >= 60:
            fn = day_range.estimate if p["side"] == "long" else day_range.estimate_low
            est = fn(hist[hist["day"].isin(days)], bars[(bars["day"] == day) & (bars["minute"] < cutoff)],
                     float(p["entry"]), cutoff, check_days=1)
            result = {"p50": est["range_all_days"]["P50"], "p75": est["range_all_days"]["P75"],
                      "new_extreme_chance": est["new_high_prob"], "sessions": len(days)}
    except Exception:
        log.exception("day range for %s failed", p["symbol"])
    settled = datetime.now(IST) - p["opened_at"] > timedelta(seconds=30)  # the entry's last bar is surely saved
    _DAY_RANGE[p["id"]] = (time.monotonic() if settled else 0.0, result if settled else None)
    if len(_DAY_RANGE) > 5000:
        _DAY_RANGE.clear()
    return result


@router.get("/paper/positions")
def open_positions():
    """Every open live-data paper position, with its last price from its trader's heartbeat; today's manual
    exits (to show a limit exit as executed); and each live trader's realized P&L today."""
    today = datetime.now(IST).date()
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT p.id, p.session_date, i.tradingsymbol AS symbol, p.side, p.quantity AS qty,
                   p.average_entry_price AS entry, p.stop_price AS stop, p.target_price AS target,
                   p.opened_at, p.initial_risk, p.exit_requested_at, p.exit_limit_price, i.tick_size, r.strategy_key
            FROM positions p
            JOIN paper_runs r ON r.id = p.run_id
            JOIN instruments i ON i.id = p.instrument_id
            WHERE r.kind = 'live_data' AND p.status = 'open'
            ORDER BY p.opened_at
            """
        ).fetchall()
        exits = conn.execute(
            """
            SELECT p.id, i.tradingsymbol AS symbol, p.side, p.quantity AS qty, r.strategy_key,
                   p.average_entry_price AS entry, p.exit_requested_at, p.exit_limit_price, p.closed_at,
                   t.exit_price, t.exit_reason, t.net_pnl
            FROM positions p
            JOIN paper_runs r ON r.id = p.run_id
            JOIN instruments i ON i.id = p.instrument_id
            LEFT JOIN trades t ON t.position_id = p.id
            WHERE r.kind = 'live_data' AND p.status = 'closed' AND p.exit_requested_at IS NOT NULL
              AND p.session_date = %s
            ORDER BY p.closed_at DESC
            """,
            (today,),
        ).fetchall()
        beats = _live_last_prices(conn)
        realized = {r["strategy_key"]: _f(r["net"]) for r in conn.execute(
            """
            SELECT r.strategy_key, sum(t.net_pnl) AS net, count(*) AS trades
            FROM trades t JOIN paper_runs r ON r.id = t.run_id
            WHERE r.kind = 'live_data' AND t.session_date = %s GROUP BY r.strategy_key
            """,
            (today,),
        ).fetchall()}
    out = []
    for p in rows:
        last = _last_price(beats, p["strategy_key"], p["symbol"])
        entry, qty, risk = float(p["entry"]), p["qty"], _f(p["initial_risk"])
        unrealized = None
        if last is not None:
            unrealized = round((last - entry) * qty if p["side"] == "long" else (entry - last) * qty, 2)
        status = None if p["exit_requested_at"] is None else "pending" if p["exit_limit_price"] is not None \
            else "exiting"
        out.append({**p, "exit_limit_price": _f(p["exit_limit_price"]), "tick_size": _f(p["tick_size"]),
                    "exit_status": status, "last": last, "unrealized": unrealized,
                    "r_multiple": round(unrealized / risk, 2) if unrealized is not None and risk else None,
                    "price_at": (beats.get(p["strategy_key"]) or {}).get("last_heartbeat_at"),
                    "day_range": _position_day_range(p),
                    "strategy_realized_today": round(realized.get(p["strategy_key"], 0.0), 2)})
    done = [{**e, "entry": _f(e["entry"]), "exit_limit_price": _f(e["exit_limit_price"]),
             "exit_price": _f(e["exit_price"]), "net_pnl": _f(e["net_pnl"]),
             # "success" = the user's exit filled; otherwise the trader closed it first (stop, target, time exit)
             "exit_status": "success" if e["exit_reason"] == "manual_exit" else "superseded"} for e in exits]
    return {"session_date": today, "positions": out, "exits_today": done,
            "realized_today": {k: round(v, 2) for k, v in sorted(realized.items())},
            "realized_today_total": round(sum(realized.values()), 2)}


class ExitRequest(BaseModel):
    limit_price: float | None = None  # None = at market


def _validate_limit(limit: float, last: float | None, tick: float) -> None:
    def bad(msg):
        raise HTTPException(status_code=422, detail=msg)
    if not math.isfinite(limit) or limit <= 0:
        bad("Limit price must be a positive number")
    if last is None:
        bad("No live price for this position yet, so a limit can't be checked; try again in a few seconds")
    ticks = limit / tick
    if abs(ticks - round(ticks)) > 1e-6:
        bad(f"Limit price must be a multiple of the tick size ₹{tick:g}")
    if abs(limit / last - 1) * 100 > LIMIT_BAND_PCT:
        bad(f"Limit ₹{limit:g} is more than {LIMIT_BAND_PCT:g}% away from the last price ₹{last:g}")


@router.post("/paper/positions/{position_id}/exit", status_code=202)
def request_exit(position_id: uuid.UUID, body: ExitRequest | None = Body(default=None)):
    """Ask the trader holding this open live-data position to close it: at market (no body or limit_price
    null), or with a limit (it stays pending until price reaches the limit). A pending limit can be changed by
    posting again; an exit already requested at market can't be changed."""
    limit = body.limit_price if body else None
    with connect() as conn, conn.transaction():
        pos = conn.execute(
            """
            SELECT p.id, p.side, p.exit_requested_at, p.exit_limit_price, i.tradingsymbol AS symbol, i.tick_size,
                   r.strategy_key
            FROM positions p JOIN paper_runs r ON r.id = p.run_id JOIN instruments i ON i.id = p.instrument_id
            WHERE p.id = %s AND r.kind = 'live_data' AND p.status = 'open'
            FOR UPDATE OF p
            """,
            (position_id,),
        ).fetchone()
        if pos is None:
            raise HTTPException(status_code=404, detail="no open live position with that id")
        if pos["exit_requested_at"] is not None and pos["exit_limit_price"] is None:
            raise HTTPException(status_code=409, detail="This position is already exiting at market")
        if limit is not None:
            last = _last_price(_live_last_prices(conn), pos["strategy_key"], pos["symbol"])
            _validate_limit(limit, last, float(pos["tick_size"] or 0.05))
        row = conn.execute(
            """
            UPDATE positions SET exit_requested_at = COALESCE(exit_requested_at, now()), exit_limit_price = %s
            WHERE id = %s RETURNING id, exit_requested_at, exit_limit_price
            """,
            (limit, position_id),
        ).fetchone()
    return {"id": row["id"], "exit_requested_at": row["exit_requested_at"],
            "exit_limit_price": _f(row["exit_limit_price"]), "exit_status": "pending" if limit is not None else "exiting"}


@router.delete("/paper/positions/{position_id}/exit")
def cancel_exit(position_id: uuid.UUID):
    """Cancel a pending limit exit (one at market can't be cancelled: it fills within seconds)."""
    with connect() as conn:
        row = conn.execute(
            """
            UPDATE positions p SET exit_requested_at = NULL, exit_limit_price = NULL
            FROM paper_runs r
            WHERE p.id = %s AND r.id = p.run_id AND r.kind = 'live_data' AND p.status = 'open'
              AND p.exit_limit_price IS NOT NULL
            RETURNING p.id
            """,
            (position_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no pending limit exit on an open position with that id")
    return {"id": row["id"], "exit_status": None}


def _add_day_ranges(rows: list[dict]) -> list[dict]:
    """Attach each trade's day-range estimate as of its entry (see _position_day_range), 4 at a time."""
    todo, n_new = [], 0
    for r in rows:
        r["day_range"] = None
        if r.get("position_id") is None:
            continue
        cached, value = _day_range_cached(r["position_id"])
        if cached:
            r["day_range"] = value
        elif n_new < _DAY_RANGE_MAX_NEW:
            todo.append(r)
            n_new += 1
    if todo:
        args = [{"id": r["position_id"], "symbol": r["symbol"], "side": r["side"], "entry": r["entry_price"],
                 "opened_at": r["entry_time"], "session_date": r["session_date"]} for r in todo]
        with ThreadPoolExecutor(max_workers=4) as pool:
            for r, value in zip(todo, pool.map(_position_day_range, args)):
                r["day_range"] = value
    return rows


def warm_day_ranges() -> None:
    """Work out the day range for the latest live trades in the background at start-up, so the Trades page
    doesn't wait on them after a restart."""
    def run():
        try:
            for _ in range(5):  # 100 new per call
                trades(run="live", start=None, end=None, symbol=None, limit=500)
        except Exception:
            log.exception("warming the day-range cache failed")

    threading.Thread(target=run, daemon=True, name="day-range-warm").start()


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
        rows = conn.execute(
            f"""
            SELECT t.id, t.run_id, t.position_id, t.session_date, i.tradingsymbol AS symbol, t.side, t.quantity AS qty,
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
    return _add_day_ranges(rows)


@router.get("/paper/performance")
def performance(run: str = "live", start: date | None = Query(None, alias="from"),
                end: date | None = Query(None, alias="to")):
    where, params = _run_filter(run)
    since = settings.trading_compound_since if run == "live" else None
    if since and (start is None or start < since):
        start = since  # the live account starts on TRADING_COMPOUND_SINCE with TRADING_ACCOUNT_CAPITAL_INR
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
        if since:  # equity at the start of the window: the account's capital plus its P&L before it
            capital = settings.trading_account_capital_inr + (_account_net(conn, since, start) if start > since else 0)
        else:
            capital = _account_limits(_strategy_limits(conn))["capital"]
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
        "capital": round(capital, 2),
        "since": start if since else None,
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


def stop_kind(side: str, entry, final_stop, initial_risk, qty) -> str | None:
    """Which stop closed a trade: the entry stop, one moved past entry (breakeven / profit lock), or one
    trailed but still at a loss. The entry stop is recovered from initial_risk, which was sized from the fill."""
    if final_stop is None or not initial_risk or not qty:
        return None
    entry, final_stop, per_share = float(entry), float(final_stop), float(initial_risk) / qty
    initial = entry - per_share if side == "long" else entry + per_share
    if abs(final_stop - initial) <= 1e-6 * entry:
        return "initial"
    return "locked_profit" if (final_stop >= entry if side == "long" else final_stop <= entry) else "trailed"


@router.get("/paper/signals")
def signals(run: str = "live", day: date | None = Query(None, alias="date"), limit: int = Query(200, le=2000)):
    where, params = _run_filter(run, "s")
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT s.id, s.created_at, s.session_date, i.tradingsymbol AS symbol, s.side, s.strategy_key,
                   s.signal_type, s.entry_reference, s.stop_reference, s.score, s.status, s.decision_reason,
                   s.rationale, p.status AS position_status, t.entry_price, t.exit_time, t.exit_price,
                   t.exit_reason, t.net_pnl, t.quantity, t.initial_risk, t.metadata->>'stop' AS final_stop
            FROM signals s JOIN instruments i ON i.id = s.instrument_id
            LEFT JOIN positions p ON p.signal_id = s.id
            LEFT JOIN trades t ON t.position_id = p.id
            WHERE {where} AND (%(day)s::date IS NULL OR s.session_date = %(day)s)
            ORDER BY s.created_at DESC LIMIT %(limit)s
            """,
            {**params, "day": day, "limit": limit},
        ).fetchall()
    for r in rows:
        r["stop_kind"] = stop_kind(r["side"], r["entry_price"], r.pop("final_stop"), r.pop("initial_risk"),
                                   r.pop("quantity")) if r["exit_reason"] == "stop" else None
    return rows


@router.get("/paper/risk-events")
def risk_events(run: str = "live", day: date | None = Query(None, alias="date"), limit: int = Query(100, le=1000),
                rule: str | None = None):
    where, params = _run_filter(run, "e")
    with connect() as conn:
        return conn.execute(
            f"SELECT e.id, e.created_at, e.session_date, e.severity, e.rule_key, e.message, e.context, "
            f"r.strategy_key FROM risk_events e LEFT JOIN paper_runs r ON r.id = e.run_id "
            f"WHERE {where} AND (%(day)s::date IS NULL OR e.session_date = %(day)s) "
            f"AND (%(rule)s::text IS NULL OR e.rule_key = %(rule)s) "
            f"ORDER BY e.created_at DESC LIMIT %(limit)s",
            {**params, "day": day, "limit": limit, "rule": rule},
        ).fetchall()


@router.get("/paper/order-wins")
def order_wins(run: str = "live", day: date | None = Query(None, alias="date")):
    """order_fade's day: the stocks that announced an order win on NSE since the last close (as the trader read
    them just after the open), which of them were in the pool, what the screener picked, and the trade.
    `status`: "complete" (the list arrived), "unavailable" (NSE could not be read after the open), "waiting"
    (no list recorded yet for that session, e.g. before 09:15) or "not_running" (no order_fade trader that day)."""
    where, params = _run_filter(run, "e")
    sig_where, _ = _run_filter(run, "s")
    with connect() as conn:
        if day is None:
            if run == "live":
                day = datetime.now(IST).date()
            else:
                last = conn.execute(
                    f"SELECT max(e.session_date) AS d FROM risk_events e JOIN paper_runs r ON r.id = e.run_id "
                    f"WHERE {where} AND r.strategy_key = 'order_fade'", params).fetchone()
                day = last["d"] or datetime.now(IST).date()
        events = conn.execute(
            f"""
            SELECT e.created_at, e.severity, e.rule_key, e.message, e.context
            FROM risk_events e JOIN paper_runs r ON r.id = e.run_id
            WHERE {where} AND r.strategy_key = 'order_fade' AND e.session_date = %(d)s
              AND e.rule_key IN ('order_wins', 'order_wins_unavailable', 'in_play_selection')
            ORDER BY e.created_at
            """,
            {**params, "d": day},
        ).fetchall()
        run_where = "r.kind = 'live_data'" if run == "live" else "r.id = %(run_id)s"
        ran = conn.execute(
            f"SELECT 1 FROM paper_runs r WHERE {run_where} AND r.strategy_key = 'order_fade' AND "
            f"(coalesce(r.replay_date, (r.started_at AT TIME ZONE 'Asia/Kolkata')::date)) = %(d)s LIMIT 1",
            {**params, "d": day},
        ).fetchone()
        signal = conn.execute(
            f"""
            SELECT s.created_at, i.tradingsymbol AS symbol, s.side, s.entry_reference, s.stop_reference, s.score,
                   s.status, s.decision_reason, s.rationale, p.status AS position_status, t.entry_price, t.exit_time,
                   t.exit_price, t.exit_reason, t.net_pnl
            FROM signals s JOIN instruments i ON i.id = s.instrument_id
            LEFT JOIN positions p ON p.signal_id = s.id LEFT JOIN trades t ON t.position_id = p.id
            WHERE {sig_where} AND s.strategy_key = 'order_fade' AND s.session_date = %(d)s
            ORDER BY s.created_at DESC LIMIT 1
            """,
            {**params, "d": day},
        ).fetchone()
    wins = next((e for e in reversed(events) if e["rule_key"] == "order_wins"), None)
    failed = next((e for e in reversed(events) if e["rule_key"] == "order_wins_unavailable"), None)
    selection = next((e for e in reversed(events) if e["rule_key"] == "in_play_selection"), None)
    picked = set((selection or {}).get("context", {}).get("symbols") or [])
    checked = (selection or {}).get("context", {}).get("symbol_checks") or {}
    announced: list[dict] = []
    if wins is not None:
        ctx = wins["context"] or {}
        in_pool = set(ctx.get("in_pool") or [])
        announced = [{"symbol": sym, "announced_at": at, "in_pool": sym in in_pool, "picked": sym in picked,
                      "checks": checked.get(sym)}
                     for sym, at in sorted((ctx.get("announced_at") or {}).items(), key=lambda kv: kv[1])]
    elif failed is not None:
        before_open = (failed["context"] or {}).get("symbols") or []
        announced = [{"symbol": sym, "announced_at": None, "in_pool": None, "picked": sym in picked,
                      "checks": checked.get(sym)}
                     for sym in sorted(before_open)]
    status = "complete" if wins else "unavailable" if failed else "waiting" if ran else "not_running"
    if signal is not None:
        signal = {**signal, "entry_reference": _f(signal["entry_reference"]),
                  "stop_reference": _f(signal["stop_reference"]), "score": _f(signal["score"]),
                  "entry_price": _f(signal["entry_price"]), "exit_price": _f(signal["exit_price"]),
                  "net_pnl": _f(signal["net_pnl"])}
    return {
        "session_date": day,
        "status": status,
        "fetched_at": wins and wins["created_at"],
        "error": failed and failed["message"],
        "announced": announced,
        "selection": selection and {"at": selection["created_at"], "symbols": sorted(picked),
                                    "reason": (selection["context"] or {}).get("reason")},
        "signal": signal,
    }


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
