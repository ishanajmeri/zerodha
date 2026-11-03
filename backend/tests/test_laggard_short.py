from datetime import date

import pandas as pd
import pytest

from app.market.calendar import trading_days
from app.research.backtest import RiskConfig, run_backtest
from app.research.costs import CostModel
from app.research.indicators import add_features
from app.research.universe import InPlayFilter, select_in_play
from app.strategies import build_strategy
from tests.bars import make_bars

NO_SLIP = CostModel(slippage_bps=0)
RISK = RiskConfig(capital=20_000, risk_per_trade=300, max_trades_per_day=1, max_open_positions=1,
                  max_daily_loss=400, allow_shorts=True)
DAYS = trading_days(date(2026, 9, 21), date(2026, 10, 30))[:8]
DAY = DAYS[-1]


def rows(closes, first_open=100.0, wick=0.02):
    out, prev = [], first_open
    for c in closes:
        out.append((prev, max(prev, c) + wick, min(prev, c) - wick, c, 1000))
        prev = c
    return out


def down_to(level, n=18):
    """Bars 0-17 falling steadily from 100 to `level` (bar 17 closes at 10:45)."""
    return [100 + (level - 100) * (i + 1) / n for i in range(n)]


def trades(closes, symbol="X", **params):
    bars = make_bars(symbol, rows(closes), DAY)
    return run_backtest(bars, build_strategy("laggard_short", **params), RISK, NO_SLIP).trades


def with_history(symbol, closes):
    """Seven flat days at 100 before DAY, so the screener has a previous close and relative volume."""
    flat = [(100.0, 100.1, 99.9, 100.0, 1000)] * 75
    return pd.concat([make_bars(symbol, flat, d) for d in DAYS[:-1]] + [make_bars(symbol, rows(closes), DAY)],
                     ignore_index=True)


def bar_ts(i):
    return pd.Timestamp(f"{DAY} 09:15", tz="Asia/Kolkata") + pd.Timedelta(minutes=5 * i)


def test_shorts_a_steady_loser_after_the_1045_bar():
    # Down 4% at the low of the day and ~2% below VWAP: short at 10:45, locks in +0.3% once 0.8% up.
    [t] = trades(down_to(96) + [96 - 0.02 * i for i in range(57)])
    assert t.side == "short" and t.entry_time == bar_ts(18) and t.entry_price == pytest.approx(96.0)
    assert t.stop == pytest.approx(96 * 0.997)
    assert t.exit_reason == "time_exit"


def test_profit_lock_after_a_bar_closes_0_8_percent_down():
    [t] = trades(down_to(96) + [95.1, 96.0] + [96.0] * 55)
    assert t.exit_reason == "stop" and t.exit_time == bar_ts(19)
    assert t.exit_price == pytest.approx(96 * 0.997)


def test_initial_stop_1_5_percent_above_the_entry_bar_close():
    [t] = trades(down_to(96) + [97.0, 97.6] + [97.6] * 55)
    assert t.exit_reason == "stop" and t.exit_price == pytest.approx(96 * 1.015)


def test_skips_a_stock_that_bounced_off_its_low():
    # 100 -> 95 by 10:15, back to 96.5 by 10:45: a third of the way up the day's range.
    closes = [100 - 5 * (i + 1) / 12 for i in range(12)] + [95 + 1.5 * (i + 1) / 6 for i in range(6)]
    assert trades(closes + [96.5] * 57) == []


def test_skips_a_small_drop():
    assert trades(down_to(98.5) + [98.5] * 57) == []
    assert len(trades(down_to(98.5) + [98.5] * 57, min_drop_pct=1.0, min_below_vwap_pct=0.5)) == 1


def test_screener_picks_only_the_loser_that_passes_every_filter():
    bounce = [100 - 5 * (i + 1) / 12 for i in range(12)] + [95 + 1.5 * (i + 1) / 6 for i in range(6)]
    bars = pd.concat([with_history("STEADY", down_to(96) + [96] * 57), with_history("BOUNCE", bounce + [96.5] * 57),
                      with_history("SMALL", down_to(98.5) + [98.5] * 57)], ignore_index=True)
    frame = pd.concat([add_features(g.reset_index(drop=True)) for _, g in bars.groupby("symbol")], ignore_index=True)
    flt = InPlayFilter(top_n=3, select_bar=18, min_rvol=0, rank_by="rvol",
                       max_day_return_pct=-3.0, max_range_pos=0.25, max_vwap_ext_pct=-1.5)
    assert select_in_play(frame, flt) == {DAY: ["STEADY"]}
