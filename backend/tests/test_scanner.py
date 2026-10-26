from datetime import date, datetime, timedelta

import pandas as pd
import pytest

from app.market.calendar import IST, trading_days
from app.research.costs import CostModel
from app.research.indicators import add_features
from app.scanner.rules import ScanRules, evaluate, rank, reward_risk, score, sector_moves
from app.scanner.run import Scanner, day_context, scan_times, today_features
from app.trading.feeds import best_quotes
from tests.bars import make_bars

DAYS = trading_days(date(2026, 9, 21), date(2026, 10, 6))
TODAY = DAYS[-1]
RULES = ScanRules()


def _flat(price=100.0, vol=1000):
    return [(price, price * 1.002, price * 0.998, price, vol)] * 75


def _breakdown_day(vol=6000, after=None):
    """Opening range 99.5-101.1, then a high-volume 5m candle closing at 99.0, below the range low."""
    rows = [(100.0, 101.1, 99.9, 100.2, vol), (100.2, 100.6, 99.5, 99.8, vol), (99.8, 100.0, 99.6, 99.7, vol),
            (99.7, 99.6, 98.9, 99.0, vol)]
    return rows + (after or [])


def _frame(today_rows, symbol="X"):
    hist = [make_bars(symbol, _flat(), d) for d in DAYS[:-1]]
    bars = pd.concat(hist + [make_bars(symbol, today_rows, TODAY)], ignore_index=True)
    return add_features(bars, opening_range_bars=RULES.or_bars)


def _scan(today_rows, spreads=None, **kw):
    f = _frame(today_rows)
    return score(evaluate(f[f["session_date"] == TODAY], RULES, spreads=spreads), RULES, **kw)


def _at(res, hh, mm):
    return res[res["scan_at"] == datetime(TODAY.year, TODAY.month, TODAY.day, hh, mm, tzinfo=IST)].iloc[0]


def test_breakdown_below_opening_range_low_is_a_hit():
    r = _at(_scan(_breakdown_day()), 9, 35)
    assert r["passed"] and r["fresh"]
    assert r["or_low"] == pytest.approx(99.5) and r["or_high"] == pytest.approx(101.1)
    assert r["stop"] == pytest.approx(99.6 * 1.0005)
    assert r["target"] == pytest.approx(99.0 - 1.6)  # below the previous day's low: measured move
    assert r["reward_risk"] >= 1.5
    assert all(r["checks"][k] for k in ("below_prev_close", "below_vwap", "rvol", "closed_below_support", "score"))
    assert r["checks"]["spread_ok"] is None  # no live quote: unknown, not failed
    # 25 (VWAP + prev close) + 25 (breakdown) + 20 (6x volume) + 0 (no market/sector data)
    # + 3.75 (spread unknown) + 0 (tiny turnover) = 73.75
    assert r["points"] == {"vwap_prev_close": 25.0, "breakdown": 25.0, "rvol": 20.0, "sector_market": 0.0,
                           "spread_liquidity": 3.8}
    assert r["score"] == pytest.approx(73.8)
    assert r["qty"] == int(100 // (r["stop"] - r["price"]))


def test_first_scan_at_0930_sees_the_range_but_cannot_confirm():
    res = _scan(_breakdown_day())
    first = res.iloc[0]
    assert first["scan_at"].time().isoformat() == "09:30:00"
    assert first["or_low"] == pytest.approx(99.5)
    assert not first["checks"]["closed_below_support"] and not first["passed"]


def test_normal_volume_scores_below_the_threshold():
    r = _at(_scan(_breakdown_day(vol=1000)), 9, 35)
    assert not r["checks"]["rvol"] and r["points"]["rvol"] == 0
    assert r["score"] < 70 and not r["passed"]


def test_weak_market_and_sector_add_points():
    f = pd.concat([_frame(_breakdown_day(), s) for s in ("A", "B", "C")])
    res = pd.concat([evaluate(g[g["session_date"] == TODAY], RULES) for _, g in f.groupby("symbol")])
    at = pd.Timestamp(datetime(TODAY.year, TODAY.month, TODAY.day, 9, 35, tzinfo=IST))
    industries = {"A": "Power", "B": "Power", "C": "Power"}
    assert sector_moves(res, industries)[(at, "Power")] == pytest.approx(-1.0)  # each stock 99.0 vs 100
    scored = score(res, RULES, {at: -0.5}, industries)
    r = scored[scored["scan_at"] == at].iloc[0]
    assert r["points"]["sector_market"] == 15.0 and r["score"] == pytest.approx(88.8)


def test_close_back_above_support_fails_and_later_closes_are_not_fresh():
    later = [(99.0, 99.2, 98.6, 98.7, 6000), (98.7, 99.8, 98.6, 99.7, 6000)]
    res = _scan(_breakdown_day(after=later))
    assert not _at(res, 9, 40)["fresh"]  # second close below the range low
    assert not _at(res, 9, 45)["checks"]["closed_below_support"]  # closed back above 99.5


def test_target_at_previous_day_low_when_it_is_below():
    hist = [make_bars("X", _flat(), d) for d in DAYS[:-2]]
    hist.append(make_bars("X", [(100, 100.2, 97.0, 100, 1000)] * 75, DAYS[-2]))  # previous low 97
    bars = pd.concat(hist + [make_bars("X", _breakdown_day(), TODAY)], ignore_index=True)
    f = add_features(bars, opening_range_bars=RULES.or_bars)
    r = _at(score(evaluate(f[f["session_date"] == TODAY], RULES), RULES), 9, 35)
    assert r["target"] == pytest.approx(97.0)


def test_reward_risk_is_net_of_costs():
    costs = CostModel()
    gross = (100 - 97) / (101 - 100)
    net = reward_risk(100, 101, 97, costs, 100)
    assert 0 < net < gross
    assert reward_risk(100, 99, 97, costs, 100) is None  # stop below entry: not a short


def test_wide_spread_is_listed_but_ranked_below_tight():
    f = pd.concat([_frame(_breakdown_day(), "WIDE"), _frame(_breakdown_day(), "TIGHT")])
    res = pd.concat([evaluate(g[g["session_date"] == TODAY], RULES, spreads={"WIDE": 0.3, "TIGHT": 0.05})
                     for _, g in f.groupby("symbol")])
    hits = rank(score(res[res["scan_at"].dt.time.astype(str) == "09:35:00"], RULES))
    assert list(hits["symbol"]) == ["TIGHT", "WIDE"] and hits["passed"].all()
    assert hits.iloc[0]["score"] - hits.iloc[1]["score"] == pytest.approx(7.5)
    assert hits.iloc[1]["checks"]["spread_ok"] is False


def test_best_quotes_from_depth():
    depth = {"buy": [{"price": 99.95, "quantity": 10}], "sell": [{"price": 100.05, "quantity": 5}]}
    assert best_quotes(depth) == (99.95, 100.05)
    assert best_quotes({"buy": [{"price": 0}], "sell": []}) == (None, None)
    assert best_quotes(None) == (None, None)


def test_scan_times_from_0930_every_five_minutes():
    times = scan_times(TODAY, 5, 15)
    assert times[0].time().isoformat() == "09:30:00" and times[1] - times[0] == timedelta(minutes=5)
    assert times[-1].time().isoformat() == "15:30:00"


def test_scanner_scans_the_candle_that_just_closed():
    hist = pd.concat([make_bars("X", _flat(), d) for d in DAYS[:-1]] +
                     [make_bars("X", _breakdown_day(), TODAY)], ignore_index=True)
    sc = Scanner(RULES, hist)
    sc.quotes["X"] = (98.99, 99.01)
    at = datetime(TODAY.year, TODAY.month, TODAY.day, 9, 35, tzinfo=IST)
    res = sc.scan(at)
    assert list(res["symbol"]) == ["X"] and res.iloc[0]["passed"]
    assert res.iloc[0]["spread_pct"] == pytest.approx(0.0202, abs=1e-3)
    assert res.iloc[0]["points"]["spread_liquidity"] == 7.5
    assert sc.scan(at + timedelta(minutes=5)).empty  # no 09:35 candle yet


def test_live_day_context_matches_the_backtest_features():
    from tests.bars import random_walk

    bars = random_walk("X", date(2026, 8, 3), date(2026, 9, 30), seed=7)
    day = sorted(bars["session_date"].unique())[-1]
    full = add_features(bars)
    want = full[full["session_date"] == day].reset_index(drop=True)
    got = today_features(bars[bars["session_date"] == day], day_context(bars[bars["session_date"] < day]))
    for col in ("bar_index", "vwap", "rvol", "prev_close", "prev_low", "turnover_cr"):
        pd.testing.assert_series_equal(got[col], want[col], check_names=False, check_dtype=False)

