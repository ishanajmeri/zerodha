import uuid
from datetime import date, datetime, timedelta

import pytest

import app.api_paper as api
from app.market.calendar import IST
from tests.bars import random_walk

DAY = date(2026, 10, 5)


def _position(side, opened=datetime(2026, 10, 5, 10, 45, 3, tzinfo=IST)):
    return {"id": uuid.uuid4(), "symbol": "X", "side": side, "entry": 100.0, "opened_at": opened, "session_date": DAY}


@pytest.fixture
def bars(monkeypatch):
    frame = random_walk("X", DAY - timedelta(days=200), DAY, seed=3, price=100.0)
    calls = []

    def fake_load_bars(symbols, tf, start, end):
        calls.append(symbols)
        return frame

    monkeypatch.setattr(api, "load_bars", fake_load_bars)
    api._DAY_RANGE.clear()
    return calls


@pytest.mark.parametrize("side", ["long", "short"])
def test_position_day_range_p50_is_on_the_trade_side(bars, side):
    dr = api._position_day_range(_position(side))
    assert dr["sessions"] >= 60 and 0 <= dr["new_extreme_chance"] <= 100
    if side == "long":
        assert 100.0 <= dr["p50"] <= dr["p75"]
    else:
        assert 100.0 >= dr["p50"] >= dr["p75"]


def test_position_day_range_is_computed_once_per_position(bars):
    p = _position("long")
    first = api._position_day_range(p)
    assert api._position_day_range(p) == first and len(bars) == 1


def test_position_day_range_failure_shows_nothing(monkeypatch):
    def boom(*a):
        raise RuntimeError("db down")

    monkeypatch.setattr(api, "load_bars", boom)
    api._DAY_RANGE.clear()
    assert api._position_day_range(_position("long")) is None


def test_trades_get_their_day_range_and_trades_without_a_position_none(bars):
    entry = datetime(2026, 10, 5, 10, 45, 3, tzinfo=IST)
    rows = [{"position_id": uuid.uuid4(), "symbol": "X", "side": "long", "entry_price": 100.0, "entry_time": entry,
             "session_date": DAY},
            {"position_id": None, "symbol": "X", "side": "long", "entry_price": 100.0, "entry_time": entry,
             "session_date": DAY}]
    out = api._add_day_ranges(rows)
    assert out[0]["day_range"]["p50"] >= 100.0 and out[1]["day_range"] is None
    api._add_day_ranges(rows)
    assert len(bars) == 1  # second call served from the cache
