import uuid
from datetime import date

from psycopg.types.json import Jsonb

from app.db import connect
from app.research.backtest import BacktestResult


def _jsonable(value):
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, date):
        return value.isoformat()
    return value


def save_backtest(result: BacktestResult, start: date, end: date, capital: float, extra: dict | None = None) -> uuid.UUID:
    backtest_id = uuid.uuid4()
    s = result.strategy
    with connect() as conn, conn.transaction():
        symbols = {t.symbol for t in result.trades}
        rows = conn.execute(
            "SELECT tradingsymbol, id FROM instruments WHERE exchange = 'NSE' AND tradingsymbol = ANY(%s)",
            (list(symbols),),
        ).fetchall()
        ids = {r["tradingsymbol"]: r["id"] for r in rows}
        conn.execute(
            """
            INSERT INTO backtests (id, strategy_key, strategy_version, parameters, start_date, end_date,
                                   initial_capital, status, metrics, completed_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'completed', %s, now())
            """,
            (backtest_id, s["key"], s["version"], Jsonb(_jsonable({**s["params"], **(extra or {})})),
             start, end, capital, Jsonb(_jsonable(result.metrics))),
        )
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO backtest_trades (backtest_id, instrument_id, session_date, side, quantity, entry_time,
                                             entry_price, exit_time, exit_price, gross_pnl, fees, slippage,
                                             net_pnl, exit_reason)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                [
                    (backtest_id, ids.get(t.symbol), t.session_date, t.side, t.qty, t.entry_time, t.entry_price,
                     t.exit_time, t.exit_price, t.gross_pnl, t.fees, t.slippage, t.net_pnl, t.exit_reason)
                    for t in result.trades
                ],
            )
    return backtest_id
