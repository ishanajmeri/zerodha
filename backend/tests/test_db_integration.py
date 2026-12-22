"""End-to-end ingestion against a real PostgreSQL, using a fake Kite client.

Runs only when TEST_DATABASE_URL is set, and always against that separate
database (it is wiped first), never the main trading_bot database:

    docker compose run --rm -e TEST_DATABASE_URL=postgresql://trading:trading_dev_only@db:5432/trading_bot_test \
        api pytest -q tests/test_db_integration.py
"""

import os
import uuid
from datetime import date, datetime, timedelta

import psycopg
import pytest

from app.config import settings
from app.kite.client import ReadOnlyKite
from app.market.calendar import IST

TEST_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture(scope="module", autouse=True)
def fresh_db():
    dbname = TEST_URL.rsplit("/", 1)[1]
    assert dbname.endswith("_test"), "refusing to wipe a database whose name doesn't end in _test"
    admin_url = TEST_URL.rsplit("/", 1)[0] + "/postgres"
    with psycopg.connect(admin_url, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)')
        conn.execute(f'CREATE DATABASE "{dbname}"')
    original = settings.database_url
    settings.database_url = TEST_URL
    from app.migrate import run_migrations

    assert "002_kite_sessions_and_instrument_names.sql" in run_migrations()
    assert run_migrations() == []  # idempotent
    yield
    settings.database_url = original


class FakeKiteSdk:
    def __init__(self, extra_symbols=()):
        self.extra = list(extra_symbols)
        self.historical_calls = []

    def instruments(self, exchange):
        base = {"exchange": "NSE", "segment": "NSE", "instrument_type": "EQ", "lot_size": 1, "tick_size": 0.05}
        rows = [{**base, "tradingsymbol": f"SYM{i}", "instrument_token": 10_000 + i, "name": f"S{i}"} for i in range(600)]
        rows += [{**base, **e} for e in self.extra]
        return rows

    def historical_data(self, token, frm, to, interval):
        self.historical_calls.append((token, frm, to, interval))
        out = []
        d = frm.date()
        while d <= to.date():
            for k in range(3):
                ts = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST) + timedelta(minutes=5 * k)
                out.append({"date": ts, "open": 100, "high": 101, "low": 99, "close": 100.5, "volume": 10})
            d += timedelta(days=1)
        # one bad candle, to exercise rejection accounting
        out.append({"date": datetime(frm.year, frm.month, frm.day, 9, 15, tzinfo=IST), "open": 100, "high": 98,
                    "low": 99, "close": 100, "volume": 1})
        return out


def test_instrument_sync_upserts_and_handles_renames():
    from app.kite.instruments import sync_instruments

    first = sync_instruments(ReadOnlyKite(sdk=FakeKiteSdk([{"tradingsymbol": "OLDNAME", "instrument_token": 99}])))
    assert first["upserted"] == 601
    # OLDNAME renamed to NEWNAME with the same token
    second = sync_instruments(ReadOnlyKite(sdk=FakeKiteSdk([{"tradingsymbol": "NEWNAME", "instrument_token": 99}])))
    assert second["deactivated"] == 1
    with psycopg.connect(TEST_URL) as conn:
        rows = dict(conn.execute("SELECT tradingsymbol, is_active FROM instruments WHERE tradingsymbol IN ('OLDNAME','NEWNAME')").fetchall())
    assert rows == {"OLDNAME": False, "NEWNAME": True}


def test_truncated_dump_is_not_applied():
    from app.kite.instruments import sync_instruments

    class Tiny(FakeKiteSdk):
        def instruments(self, exchange):
            return super().instruments(exchange)[:10]

    with pytest.raises(RuntimeError, match="incomplete"):
        sync_instruments(ReadOnlyKite(sdk=Tiny()))


def test_backfill_stores_valid_candles_and_is_rerunnable():
    from app.kite.historical import _Throttle, backfill_symbol

    sdk = FakeKiteSdk()
    kite = ReadOnlyKite(sdk=sdk)
    # Oct 5-9 2026: Mon-Fri, all trading days
    r = backfill_symbol(kite, "SYM1", "5m", date(2026, 10, 5), date(2026, 10, 9), throttle=_Throttle(0))
    assert r.stored == 15
    assert r.rejected == {"inconsistent_ohlc": 1}
    r2 = backfill_symbol(kite, "SYM1", "5m", date(2026, 10, 5), date(2026, 10, 9), throttle=_Throttle(0))
    assert r2.stored == 15
    with psycopg.connect(TEST_URL) as conn:
        count = conn.execute("SELECT count(*) FROM candles WHERE timeframe = '5m'").fetchone()[0]
        state = conn.execute("SELECT rows_ingested, rows_rejected FROM candle_ingestion_state").fetchone()
    assert count == 15
    assert state == (30, 2)


def test_backfill_unknown_symbol_fails():
    from app.kite.historical import backfill_symbol

    with pytest.raises(LookupError):
        backfill_symbol(ReadOnlyKite(sdk=FakeKiteSdk()), "NOPE", "5m", date(2026, 10, 5), date(2026, 10, 5))


def test_research_loads_candles_and_saves_backtest():
    from app.research.backtest import RiskConfig, run_backtest
    from app.research.data import load_bars
    from app.research.store import save_backtest
    from app.strategies import build_strategy

    bars = load_bars(["SYM1"], "5m", date(2026, 10, 5), date(2026, 10, 9))
    assert len(bars) == 15
    assert str(bars["ts"].dt.tz) == "Asia/Kolkata" and bars["session_date"].nunique() == 5
    result = run_backtest(bars, build_strategy("drift_short"), RiskConfig(allow_shorts=True))
    bid = save_backtest(result, date(2026, 10, 5), date(2026, 10, 9), 20_000, extra={"symbols": ["SYM1"]})
    with psycopg.connect(TEST_URL) as conn:
        row = conn.execute("SELECT status, metrics->>'sessions' FROM backtests WHERE id = %s", (bid,)).fetchone()
    assert row == ("completed", "5")


def test_replay_day_and_dashboard_api():
    """Store 1m candles for a day, replay it through the paper trader, read results via the API."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.strategies import STRATEGIES
    from app.strategies.base import Signal, Strategy
    from app.trading.run import run_replay

    class FirstBarLong(Strategy):
        key, version, defaults = "test_first_bar_long", "1", {}

        def on_bar(self, bar, state):
            if bar.bar_index == 3 and not state.get("done"):
                state["done"] = True
                return Signal("long", bar.close - 1.0, 2.0, 1.0, {"trigger": "test"})

    STRATEGIES[FirstBarLong.key] = FirstBarLong
    day = date(2026, 10, 12)
    rows = []
    start = datetime(2026, 10, 12, 9, 15, tzinfo=IST)
    for i in range(375):
        # Drifts up 0.01/min from 100: entry ~100.2 at 09:35, +2R target (~2 points) hit around 11:35.
        o = 100 + i * 0.01
        rows.append((start + timedelta(minutes=i), o, o + 0.02, o - 0.02, o + 0.01, 100))
    with psycopg.connect(TEST_URL) as conn:
        iid = conn.execute("SELECT id FROM instruments WHERE tradingsymbol = 'SYM2'").fetchone()[0]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO candles (instrument_id, timeframe, candle_start, open, high, low, close, volume, source, "
                "is_complete) VALUES (%s, '1m', %s, %s, %s, %s, %s, %s, 'historical', TRUE)",
                [(iid, *r) for r in rows],
            )
    # Isolate from whatever strategy/screener the local .env configures.
    overrides = {"trading_symbols": "SYM2", "trading_universe": "symbols", "trading_strategy": FirstBarLong.key,
                 "trading_strategy_params": "{}", "trading_in_play_top": 0, "trading_market_symbol": None}
    saved = {k: getattr(settings, k) for k in overrides}
    for k, v in overrides.items():
        setattr(settings, k, v)
    try:
        out = run_replay(day)
    finally:
        for k, v in saved.items():
            setattr(settings, k, v)
    assert out["trades"] == 1 and out["realized"] > 0

    with TestClient(app) as client:
        run_id = out["run_id"]
        runs = client.get("/paper/runs").json()
        assert runs[0]["id"] == run_id and runs[0]["status"] == "completed"
        trades = client.get("/paper/trades", params={"run": run_id}).json()
        assert len(trades) == 1 and trades[0]["exit_reason"] == "target" and trades[0]["symbol"] == "SYM2"
        perf = client.get("/paper/performance", params={"run": run_id}).json()
        assert perf["summary"]["trades"] == 1 and perf["daily"][0]["session_date"] == "2026-10-12"
        ov = client.get("/paper/overview", params={"run": run_id}).json()
        assert ov["today"]["closed"] == 1 and ov["open_positions"] == []
        sigs = client.get("/paper/signals", params={"run": run_id}).json()
        assert sigs[0]["status"] == "executed"
        assert client.get("/paper/overview").status_code == 200  # live view with no live runs yet
        assert client.get("/paper/trades", params={"run": "nope"}).status_code == 400
        with psycopg.connect(TEST_URL) as conn:
            events = [r[0] for r in conn.execute(
                "SELECT event_type FROM order_events e JOIN orders o ON o.id = e.order_id "
                "WHERE o.run_id = %s ORDER BY e.id", (uuid.UUID(run_id),)).fetchall()]
        assert events == ["created", "submitted", "filled"] * 2


def test_crash_recovery_only_restores_this_strategys_state():
    """Two traders (one per strategy) share the database: a restarted one must not adopt the other's positions
    or count its trades against its own limits."""
    from app.trading.risk import RiskConfig
    from app.trading.session import OpenPosition
    from app.trading.store import PaperStore

    day = date(2026, 10, 30)
    with psycopg.connect(TEST_URL) as conn:
        iid = conn.execute("SELECT id FROM instruments WHERE tradingsymbol = 'SYM2'").fetchone()[0]

    def position(store, key, side):
        store.create_run("live_data", {"key": key, "version": "1", "params": {}}, ["SYM2"], "5m", RiskConfig())
        p = OpenPosition(None, None, "SYM2", iid, side, 10, 100.0, datetime(2026, 10, 30, 9, 45, tzinfo=IST), 98.0,
                         None, 20.0, 1.0, 0.0, day)
        p.position_id = store.open_position(p)
        return p

    drift, noise = PaperStore(), PaperStore()
    closed = position(drift, "drift_short", "short")
    drift.close_position(closed, 99.0, datetime(2026, 10, 30, 10, 0, tzinfo=IST), "stop", 10.0, 2.0, 0.0, 8.0)
    position(drift, "drift_short", "short")
    position(noise, "noise_breakout", "long")
    d, n = PaperStore().live_state(day, "drift_short"), PaperStore().live_state(day, "noise_breakout")
    assert [r["side"] for r in d["positions"]] == ["short"] and d["closed_trades"] == 1 and d["net"] == 8.0
    assert [r["side"] for r in n["positions"]] == ["long"] and n["closed_trades"] == 0 and n["net"] == 0.0


def test_closed_lender_position_releases_shared_capital():
    from app.trading.risk import RiskConfig
    from app.trading.session import OpenPosition
    from app.trading.store import PaperStore

    day = date(2026, 10, 30)
    with psycopg.connect(TEST_URL) as conn:
        iid = conn.execute("SELECT id FROM instruments WHERE tradingsymbol = 'SYM2'").fetchone()[0]

    store = PaperStore()
    store.create_run("live_data", {"key": "capital_lender_test", "version": "1", "params": {}}, ["SYM2"], "5m",
                     RiskConfig())
    position = OpenPosition(None, None, "SYM2", iid, "long", 10, 100.0,
                            datetime(2026, 10, 30, 9, 45, tzinfo=IST), 98.0, None, 20.0, 1.0, 0.0, day)
    position.position_id = store.open_position(position)

    assert store.strategies_with_positions(day, ["capital_lender_test"]) == {"capital_lender_test"}
    store.close_position(position, 101.0, datetime(2026, 10, 30, 10, 0, tzinfo=IST), "target", 10.0, 2.0, 0.0, 8.0)
    assert store.strategies_with_positions(day, ["capital_lender_test"]) == set()


def test_manual_exit_request_from_the_dashboard_api():
    """The dashboard lists open live positions and flags one for exit; the store reports the flag to its trader."""
    from fastapi.testclient import TestClient

    from app.main import app
    from app.trading.risk import RiskConfig
    from app.trading.session import OpenPosition
    from app.trading.store import PaperStore

    day = datetime.now(IST).date()  # today: the dashboard lists today's manual exits
    with psycopg.connect(TEST_URL) as conn:
        iid = conn.execute("SELECT id FROM instruments WHERE tradingsymbol = 'SYM3'").fetchone()[0]
    store = PaperStore()
    store.create_run("live_data", {"key": "manual_exit_test", "version": "1", "params": {}}, ["SYM3"], "5m",
                     RiskConfig())
    pos = OpenPosition(None, None, "SYM3", iid, "long", 10, 100.0, datetime(2026, 11, 5, 10, 45, tzinfo=IST), 98.0,
                       None, 20.0, 1.0, 0.0, day)
    pos.position_id = store.open_position(pos)
    store.heartbeat("running", {"last_prices": {"SYM3": 101.5}})
    assert store.exit_requests([pos.position_id]) == {}

    with TestClient(app) as client:
        body = client.get("/paper/positions").json()
        assert body["realized_today"] == {} and body["realized_today_total"] == 0  # no closed trades on the test day
        (row,) = [p for p in body["positions"] if p["id"] == str(pos.position_id)]
        assert row["symbol"] == "SYM3" and row["strategy_key"] == "manual_exit_test" and row["last"] == 101.5
        assert row["unrealized"] == 15.0 and row["r_multiple"] == 0.75 and row["exit_requested_at"] is None
        assert row["exit_status"] is None and row["tick_size"] == 0.05
        url = f"/paper/positions/{pos.position_id}/exit"
        # limit validation
        for bad, why in ((-1, "positive"), (0, "positive"), (102.03, "tick size"), (130.0, "20%"), (70.0, "20%")):
            res = client.post(url, json={"limit_price": bad})
            assert res.status_code == 422 and why in res.json()["detail"], (bad, res.json())
        assert client.post(url, json={"limit_price": "abc"}).status_code == 422
        assert store.exit_requests([pos.position_id]) == {}  # nothing placed by a rejected request
        # a limit exit rests as pending, can be changed and cancelled
        res = client.post(url, json={"limit_price": 102.05})
        assert res.status_code == 202 and res.json()["exit_status"] == "pending"
        assert store.exit_requests([pos.position_id]) == {pos.position_id: 102.05}
        assert client.post(url, json={"limit_price": 102.5}).status_code == 202
        (row,) = [p for p in client.get("/paper/positions").json()["positions"] if p["id"] == str(pos.position_id)]
        assert row["exit_status"] == "pending" and row["exit_limit_price"] == 102.5
        assert client.delete(url).status_code == 200
        assert store.exit_requests([pos.position_id]) == {}
        # at market: can't then be changed or cancelled
        res = client.post(url)
        assert res.status_code == 202 and res.json()["exit_requested_at"] and res.json()["exit_status"] == "exiting"
        assert store.exit_requests([pos.position_id]) == {pos.position_id: None}
        assert client.post(url, json={"limit_price": 102.0}).status_code == 409
        assert client.delete(url).status_code == 404
        store.close_position(pos, 101.5, datetime.now(IST), "manual_exit", 15.0, 2.0, 0.0, 13.0)
        assert store.exit_requests([pos.position_id]) == {}  # closed: nothing left to do
        (done,) = [e for e in client.get("/paper/positions").json()["exits_today"] if e["id"] == str(pos.position_id)]
        assert done["exit_status"] == "success" and done["exit_price"] == 101.5
        assert client.post(url).status_code == 404
        assert client.post(f"/paper/positions/{uuid.uuid4()}/exit").status_code == 404
