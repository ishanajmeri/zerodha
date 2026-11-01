from datetime import date

import pandas as pd
import pytest

from app.market.calendar import trading_days
from app.research.backtest import RiskConfig, run_backtest
from app.research.costs import CostModel
from app.research.indicators import add_features, noise_strength
from app.research.universe import InPlayFilter, select_in_play
from app.strategies import build_strategy
from tests.bars import make_bars

NO_SLIP = CostModel(slippage_bps=0)
RISK = RiskConfig(capital=20_000, risk_per_trade=50, max_trades_per_day=1, max_open_positions=1,
                  max_daily_loss=200, allow_shorts=True)
DAYS = trading_days(date(2026, 9, 1), date(2026, 10, 30))[:16]
TODAY = DAYS[-1]


def rows(closes, first_open=100.0, wick=0.02, volume=1000):
    out, prev = [], first_open
    for c in closes:
        out.append((prev, max(prev, c) + wick, min(prev, c) - wick, c, volume))
        prev = c
    return out


def quiet_day():
    """Opens at 100 and closes each bar 0.2% from it: sigma = 0.002 at every time of day."""
    return [(100.0, 100.25, 99.75, 100.2 if i % 2 else 99.8, 1000) for i in range(75)]


def history(today, symbol="X"):
    frames = [make_bars(symbol, quiet_day(), d) for d in DAYS[:-1]]
    return pd.concat(frames + [make_bars(symbol, today, TODAY)], ignore_index=True)


def up_to(level, n=6):
    return [100 + (level - 100) * (i + 1) / n for i in range(n)]


def trade(closes, **params):
    res = run_backtest(history(rows(closes)), build_strategy("noise_breakout", **params), RISK, NO_SLIP)
    assert len(res.trades) == 1
    return res.trades[0]


def bar_ts(i):
    return pd.Timestamp(f"{TODAY} 09:15", tz="Asia/Kolkata") + pd.Timedelta(minutes=5 * i)


def test_noise_sigma_and_strength():
    f = add_features(history(rows(up_to(102) + [102] * 69)))
    bar5 = f[(f["session_date"] == TODAY) & (f["bar_index"] == 5)].iloc[0]
    assert bar5["noise_sigma"] == pytest.approx(0.002)
    assert bar5["day_open"] == 100.0
    side, strength = noise_strength(bar5["close"], bar5["day_open"], bar5["prev_close"], bar5["noise_sigma"])
    # Upper band = max(open 100, prev close 99.8) * 1.002 = 100.2.
    assert side == 1 and strength == pytest.approx((102 / 100.2 - 1) / 0.002)


def test_long_breakout_enters_after_the_0945_bar_and_rides_the_trend():
    t = trade(up_to(102) + [102 + 0.03 * i for i in range(69)])
    assert t.side == "long" and t.entry_time == bar_ts(6) and t.entry_price == pytest.approx(102.0)
    assert t.stop == pytest.approx(102 * 1.0015)  # moved to breakeven once a bar closed 1.5% up
    assert t.exit_reason == "time_exit"


def test_trailing_exit_on_the_next_check_bar():
    # Back to 100: below VWAP but above the 2% stop (99.96). Checked on the 10:10 bar's close, out at 10:15.
    t = trade(up_to(102) + [101.0, 100.5, 100.0] + [100.0] * 66)
    assert t.exit_reason == "strategy_exit" and t.exit_time == bar_ts(12)
    assert t.exit_price == pytest.approx(100.0)


def test_breakeven_stop_after_a_bar_closes_1_5_percent_up():
    t = trade(up_to(102) + [103.6, 102.0] + [102.0] * 67)
    assert t.exit_reason == "stop" and t.exit_time == bar_ts(7)
    assert t.exit_price == pytest.approx(102 * 1.0015)


def test_breakeven_can_be_turned_off():
    t = trade(up_to(102) + [103.6, 102.0] + [102.0] * 67, breakeven_trigger_pct=None)
    # No breakeven stop: 102 stays above VWAP (it averages in the climb from 100) and the band, so it holds.
    assert t.exit_reason == "time_exit"


def test_giveback_stop_keeps_70_percent_of_the_best_gain_after_3_percent():
    # Best close 105.1 (+3.04%): the stop locks in 70% of that gain, and the drop to 103 takes it out.
    t = trade(up_to(102) + [103.0, 104.0, 105.1, 103.0] + [103.0] * 65)
    assert t.exit_reason == "stop" and t.exit_time == bar_ts(9)
    assert t.exit_price == pytest.approx(102 * (1 + (105.1 / 102 - 1) * 0.7))


def test_giveback_can_be_turned_off():
    t = trade(up_to(102) + [103.0, 104.0, 105.1, 103.0] + [103.0] * 65, giveback_trigger_pct=None)
    assert t.stop == pytest.approx(102 * 1.0015) and t.exit_reason == "time_exit"


def test_short_breakdown():
    t = trade(up_to(98) + [98 - 0.03 * i for i in range(69)])
    assert t.side == "short" and t.stop == pytest.approx(98 * 0.9985)


def test_no_signal_inside_the_band():
    res = run_backtest(history(quiet_day()), build_strategy("noise_breakout"), RISK, NO_SLIP)
    assert res.trades == []


def test_screener_picks_the_strongest_breakout_and_skips_excluded():
    bars = pd.concat([history(rows(up_to(101) + [101] * 69), "WEAK"),
                      history(rows(up_to(103) + [103] * 69), "STRONG"),
                      history(rows(up_to(97.5) + [97.5] * 69), "DOWN")], ignore_index=True)
    frame = pd.concat([add_features(g.reset_index(drop=True)) for _, g in bars.groupby("symbol")], ignore_index=True)
    flt = InPlayFilter(top_n=1, select_bar=6, min_rvol=0, rank_by="noise")
    assert select_in_play(frame, flt)[TODAY] == ["STRONG"]
    assert select_in_play(frame, InPlayFilter(top_n=1, select_bar=6, min_rvol=0, rank_by="noise",
                                              exclude_symbols=("STRONG",)))[TODAY] == ["DOWN"]


def test_position_closes_at_session_end_when_no_bar_reaches_force_exit():
    # The session's data ends at 10:10 (before FORCE_EXIT_BY): the trade closes at that bar's close and
    # doesn't block the next session's entry.
    risk = RiskConfig(capital=20_000, risk_per_trade=50, max_trades_per_day=1, max_open_positions=1,
                      max_daily_loss=200, allow_shorts=True)
    day1 = rows(up_to(102) + [102 + 0.03 * i for i in range(7)])
    nxt = trading_days(TODAY, date(2026, 12, 31))[1]
    bars = pd.concat([history(day1), make_bars("X", rows(up_to(104) + [104] * 69), nxt)], ignore_index=True)
    res = run_backtest(bars, build_strategy("noise_breakout"), risk, NO_SLIP)
    first = res.trades[0]
    assert first.exit_reason == "session_end" and first.exit_time == bar_ts(12)
    assert first.exit_price == pytest.approx(102 + 0.03 * 6)
    assert res.trades[1].session_date == nxt
