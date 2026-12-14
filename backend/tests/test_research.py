from datetime import date, time

import pandas as pd
import pytest

from app.research.backtest import RiskConfig, run_backtest
from app.research.costs import CostModel
from app.research.indicators import add_features
from app.research.walkforward import walk_forward
from app.strategies import STRATEGIES, build_strategy
from app.strategies.base import Signal, Strategy
from tests.bars import make_bars, random_walk

NO_SLIP = CostModel(slippage_bps=0)
RISK = RiskConfig(capital=20_000, risk_per_trade=50, max_trades_per_day=5, max_open_positions=2,
                  max_daily_loss=200, allow_shorts=True)


class Scripted(Strategy):
    """Emits fixed signals at given bar indices, for exercising the engine."""

    key = "scripted"
    version = "test"
    defaults = {"signals": {}}

    def on_bar(self, bar, state):
        return self.params["signals"].get((bar.symbol, bar.bar_index))


def flat(n, price=100.0):
    return [(price, price + 0.2, price - 0.2, price)] * n


# --- costs -------------------------------------------------------------------

def test_brokerage_is_capped_at_20_rupees():
    c = CostModel()
    big = c.order_charges("buy", 1000, 1000)  # ₹10L turnover -> 0.03% = ₹300, capped at ₹20
    assert big < 20 * 1.18 + 1_000_000 * (0.0000307 * 1.18 + 0.000001 * 1.18 + 0.00003) + 0.01


def test_stt_only_on_sell_and_stamp_only_on_buy():
    c = CostModel()
    buy, sell = c.order_charges("buy", 100, 100), c.order_charges("sell", 100, 100)
    turnover = 10_000
    assert sell - buy == pytest.approx(turnover * 0.00025 - turnover * 0.00003)


# --- indicators --------------------------------------------------------------

def test_features_are_causal():
    bars = random_walk("X", date(2026, 9, 1), date(2026, 9, 10), seed=1)
    full = add_features(bars)
    cut = 200
    partial = add_features(bars.iloc[:cut])
    cols = ["ema_fast", "ema_slow", "rsi", "atr", "vwap", "volume_avg", "or_high", "or_low"]
    pd.testing.assert_frame_equal(full[cols].iloc[:cut].reset_index(drop=True), partial[cols].reset_index(drop=True))


def test_opening_range_hidden_until_complete():
    rows = [(100, 101, 99, 100), (100, 102, 99.5, 101), (101, 101.5, 98, 99), (99, 105, 99, 104)]
    f = add_features(make_bars("X", rows), opening_range_bars=3)
    assert f["or_high"].iloc[:3].isna().all()
    assert (f["or_high"].iloc[3], f["or_low"].iloc[3]) == (102, 98)


def test_vwap_resets_each_session():
    a = make_bars("X", [(100, 100, 100, 100, 10)] * 2, date(2026, 10, 5))
    b = make_bars("X", [(200, 200, 200, 200, 10)] * 2, date(2026, 10, 6))
    f = add_features(pd.concat([a, b], ignore_index=True))
    assert list(f["vwap"]) == [100, 100, 200, 200]


# --- engine ------------------------------------------------------------------

def test_signal_fills_next_open_and_hits_target():
    rows = flat(3) + [(100, 100.5, 99.8, 100.4), (101, 103, 100.9, 102.5)] + flat(10, 102)
    sig = Signal("long", stop=99.0, target_r=2.0)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): sig}), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.entry_price == 100.0  # bar 3's open, not bar 2's close
    assert t.qty == 50  # ₹50 risk / ₹1 stop distance
    assert t.target == 102.0
    assert t.exit_reason == "target" and t.exit_price == 102.0
    assert t.net_pnl == pytest.approx(100 - t.fees)


def test_stop_wins_when_bar_touches_both():
    rows = flat(3) + [(100, 103, 98, 100)] + flat(5)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): Signal("long", 99.0, 2.0)}), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.exit_reason == "stop" and t.exit_price == 99.0


def test_gap_through_stop_fills_at_open():
    rows = flat(4) + [(97, 97.5, 96.5, 97)] + flat(5, 97)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): Signal("long", 99.0, 2.0)}), RISK, NO_SLIP)
    assert res.trades[0].exit_price == 97


def test_short_trade_pnl_sign():
    rows = flat(3) + [(100, 100.1, 97.5, 98)] + flat(5, 98)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): Signal("short", 101.0, 2.0)}), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.exit_reason == "target" and t.qty == 50 and t.gross_pnl == pytest.approx(100)  # ₹2 move x 50


def test_short_entry_at_a_lower_band_lock_fills_once_the_price_trades_both_ways():
    # Bar 2 is pinned at 95 (lower band). Bar 3 drops to 90 and bounces to close at 91: the short fills there,
    # not at the locked 95, and bar 3's own range cannot stop it out.
    rows = flat(2) + [(95, 95, 95, 95), (95, 95, 90, 91)] + flat(6, 91)
    sig = Signal("short", stop=94.0, target_r=2.0)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): sig}), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.entry_price == 91 and t.entry_time.time() == time(9, 30) and t.exit_reason != "stop"
    assert res.skipped["entry_delayed_price_lock"] == 1


def test_short_entry_is_dropped_when_the_price_goes_from_one_lock_to_the_next():
    rows = flat(2) + [(95, 95, 95, 95), (95, 95, 90, 90), (90, 90, 90, 90), (90, 91, 89, 90.5)] + flat(6, 90.5)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): Signal("short", 97.0, 2.0)}), RISK, NO_SLIP)
    assert not res.trades and res.skipped["entry_price_locked"] == 1


def test_long_entry_is_not_delayed_by_a_lower_band_lock():
    rows = flat(2) + [(95, 95, 95, 95), (95, 95.5, 94.8, 95.2)] + flat(6, 95.2)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): Signal("long", 94.0, 2.0)}), RISK, NO_SLIP)
    assert res.trades[0].entry_price == 95 and "entry_delayed_price_lock" not in res.skipped


def test_shorts_blocked_unless_allowed():
    rows = flat(10)
    risk = RiskConfig(allow_shorts=False)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): Signal("short", 101.0, 2.0)}), risk, NO_SLIP)
    assert res.trades == [] and res.skipped["shorts_disabled"] == 1


def test_time_exit_and_entry_cutoff():
    rows = flat(75)
    # bar 70 = 15:05 signal -> fill 15:10 is after the 14:45 cutoff; bar 60 = 14:15 -> fill 14:20 ok
    sigs = {("X", 60): Signal("long", 95.0, 10.0), ("X", 70): Signal("long", 95.0, 10.0)}
    res = run_backtest(make_bars("X", rows), Scripted(signals=sigs), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.exit_reason == "time_exit" and t.exit_time.time() == time(14, 50)
    assert res.skipped["after_entry_cutoff"] == 1


def test_leftover_capital_under_half_a_position_is_not_traded():
    from app.trading.risk import position_size

    risk = RiskConfig(capital=40_000, risk_per_trade=400)
    # ₹400 risk on a 1% stop wants 400 shares at ₹100: the whole ₹40k.
    assert position_size(risk, "short", 100.0, 101.0, 0.0) == (400, 1.0)
    assert position_size(risk, "short", 100.0, 101.0, 20_000.0) == (200, 1.0)  # half of it is still a position
    assert position_size(risk, "short", 100.0, 101.0, 31_000.0) == (0, "size_below_minimum")  # 90 shares left
    assert position_size(risk, "short", 100.0, 101.0, 39_950.0) == (0, "size_below_one_share")
    # A wide stop that needs little capital still fits next to a big position.
    assert position_size(risk, "short", 100.0, 105.0, 31_000.0) == (80, 5.0)
    # min_position_fraction=0 takes whatever fits, as before.
    assert position_size(RiskConfig(capital=40_000, risk_per_trade=400, min_position_fraction=0), "short", 100.0, 101.0,
                         31_000.0) == (90, 1.0)



def test_leverage_capped_by_the_stocks_own_mis_leverage():
    from app.trading.risk import position_size

    # 5x: ₹1.25L pot -> up to ₹6.25L; ₹12,500 risk on a 1% stop wants 12,500 shares at ₹100 = ₹12.5L.
    risk = RiskConfig(capital=125_000, risk_per_trade=12_500, leverage=5.0)
    assert position_size(risk, "short", 100.0, 101.0, 0.0) == (6250, 1.0)
    assert position_size(risk, "short", 100.0, 101.0, 0.0, max_leverage=5.0) == (6250, 1.0)
    assert position_size(risk, "short", 100.0, 101.0, 0.0, max_leverage=2.0) == (2500, 1.0)  # stock allows 2x
    assert position_size(risk, "short", 100.0, 101.0, 0.0, max_leverage=1.0) == (1250, 1.0)  # unknown stock: 1x
    # The stock's leverage never raises the account's: 1x stays 1x on a 5x stock.
    assert position_size(RiskConfig(capital=125_000, risk_per_trade=12_500), "short", 100.0, 101.0, 0.0,
                         max_leverage=5.0) == (1250, 1.0)
    # A wide stop needs less than the cap: the risk decides.
    assert position_size(risk, "long", 100.0, 96.0, 0.0, max_leverage=5.0) == (3125, 4.0)


def test_size_capped_by_capital():
    rows = flat(10, 1000.0)
    res = run_backtest(make_bars("X", rows), Scripted(signals={("X", 2): Signal("long", 999.9, 2.0)}), RISK, NO_SLIP)
    assert res.trades[0].qty == 20  # ₹20,000 / ₹1000, not ₹50 / ₹0.1 = 500


def test_daily_loss_limit_blocks_new_entries():
    # Each trade loses ₹50 + fees; after 4 losers realized loss > ₹200, the 5th is blocked.
    rows = []
    for _ in range(6):
        rows += flat(2) + [(100, 100.1, 98.9, 99)] + flat(2)
    sigs = {("X", i * 5 + 1): Signal("long", 99.0, 5.0) for i in range(6)}
    res = run_backtest(make_bars("X", rows), Scripted(signals=sigs), RISK, NO_SLIP)
    assert len(res.trades) == 4
    assert res.skipped["daily_loss_limit"] >= 1


def test_max_open_positions_across_symbols():
    bars = pd.concat([make_bars(s, flat(10)) for s in ("A", "B", "C")], ignore_index=True)
    sigs = {(s, 2): Signal("long", 95.0, 10.0) for s in ("A", "B", "C")}
    res = run_backtest(bars, Scripted(signals=sigs), RISK, NO_SLIP)
    assert len(res.trades) == 2 and res.skipped["max_open_positions"] == 1


# --- strategies and walk-forward --------------------------------------------

@pytest.mark.parametrize("key", sorted(STRATEGIES))
def test_strategies_run_on_random_data(key):
    bars = pd.concat([random_walk(s, date(2026, 8, 3), date(2026, 9, 30), seed=i) for i, s in enumerate("ABC")],
                     ignore_index=True)
    res = run_backtest(bars, build_strategy(key), RiskConfig(allow_shorts=True))
    m = res.metrics
    assert m["sessions"] > 30
    assert m["trades"] / m["sessions"] <= 5
    for t in res.trades:
        assert t.exit_time.time() <= time(15, 15) and t.entry_time.time() < time(14, 45)
        assert t.exit_time.date() == t.entry_time.date()


def test_drift_short_enters_at_second_bar_with_stop_above():
    res = run_backtest(make_bars("X", flat(75, 100)), build_strategy("drift_short", stop_pct=2.0), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.side == "short" and t.entry_time.time() == time(9, 20) and t.stop == pytest.approx(102.0)
    assert t.exit_reason == "time_exit" and t.exit_time.time() == time(14, 50)


def test_drift_short_takes_profit_at_target_r():
    bars = flat(2) + [(99, 99.2, 95.5, 96)] + flat(72, 96)
    res = run_backtest(make_bars("X", bars), build_strategy("drift_short", stop_pct=2.0, target_r=2.0), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.exit_reason == "target" and t.exit_price == pytest.approx(96.0)  # 100 - 2 x ₹2 risk


def test_unknown_parameter_rejected():
    with pytest.raises(ValueError):
        build_strategy("drift_short", nope=1)


def test_walk_forward_only_counts_test_sessions():
    bars = random_walk("A", date(2026, 6, 1), date(2026, 9, 30), seed=7)
    wf = walk_forward(bars, "drift_short", {"stop_pct": [1.0, 2.0]}, train_sessions=20, test_sessions=10,
                      risk=RiskConfig(allow_shorts=True), min_trades=1)
    assert len(wf.folds) >= 5
    test_days = {d for f in wf.folds for d in pd.date_range(f.test[0], f.test[1]).date}
    assert all(t.session_date in test_days for t in wf.oos_trades)
    assert wf.oos_metrics["sessions"] == 10 * len(wf.folds)


# --- session context and in-play selection ------------------------------------

def test_session_context_is_causal():
    bars = random_walk("X", date(2026, 8, 3), date(2026, 9, 10), seed=3)
    full = add_features(bars)
    cut = 1500
    partial = add_features(bars.iloc[:cut])
    cols = ["prev_close", "prev_high", "prev_low", "gap_pct", "range_pct", "range3_pct", "day_high", "day_low", "rvol", "drift_pct",
            "noise_sigma"]
    pd.testing.assert_frame_equal(full[cols].iloc[:cut].reset_index(drop=True), partial[cols].reset_index(drop=True))


def test_session_features_match_add_features():
    from app.research.indicators import next_session_context, session_features

    bars = random_walk("X", date(2026, 8, 3), date(2026, 9, 10), seed=5)
    short_day = bars["session_date"].unique()[-4]  # a short session: some bar indexes have fewer samples
    bars = bars.drop(bars.index[bars["session_date"] == short_day][-20:]).reset_index(drop=True)
    last = bars["session_date"].iloc[-1]
    want = add_features(bars)
    want = want[want["session_date"] == last].reset_index(drop=True)
    got = session_features(bars[bars["session_date"] == last], next_session_context(bars[bars["session_date"] < last]))
    cols = ["bar_index", "prev_close", "prev_high", "prev_low", "gap_pct", "range_pct", "day_high", "day_low", "rvol",
            "drift_pct", "turnover_cr", "sessions_before", "day_open", "noise_sigma", "vwap", "ret_3bars_pct", "range3_pct"]
    pd.testing.assert_frame_equal(got[cols], want[cols], check_dtype=False)


def test_gap_and_prev_day_levels():
    d1, d2 = date(2026, 10, 5), date(2026, 10, 6)
    bars = pd.concat([make_bars("X", flat(75, 100.0), d1), make_bars("X", flat(75, 103.0), d2)], ignore_index=True)
    f = add_features(bars)
    day2 = f[f["session_date"] == d2].iloc[0]
    assert day2["prev_close"] == 100.0 and day2["prev_high"] == pytest.approx(100.2)
    assert day2["gap_pct"] == pytest.approx(3.0)


def _two_symbols_day(vol_x, vol_y, days=8):
    from app.market.calendar import trading_days

    frames = []
    for i, d in enumerate(trading_days(date(2026, 9, 21), date(2026, 10, 5))[:days]):
        last = i == days - 1
        for sym, vol in (("X", vol_x), ("Y", vol_y)):
            rows = [(100, 100.2, 99.8, 100, vol if last else 1000)] * 75
            frames.append(make_bars(sym, rows, d))
    return pd.concat(frames, ignore_index=True)


def test_in_play_picks_highest_relative_volume():
    from app.research.universe import InPlayFilter, select_in_play

    frame = pd.concat([add_features(g) for _, g in _two_symbols_day(5000, 1200).groupby("symbol")])
    sel = select_in_play(frame, InPlayFilter(top_n=1, min_rvol=1.5))
    last = max(sel)
    assert sel[last] == ["X"]
    # Nothing qualifies when no stock trades unusual volume.
    assert select_in_play(frame, InPlayFilter(top_n=1, min_rvol=10)) == {}


def test_backtest_trades_only_selected_symbols_after_selection_bar():
    from app.research.universe import InPlayFilter

    bars = _two_symbols_day(5000, 1200)
    last = max(bars["session_date"])
    sigs = {("X", 0): Signal("long", 95.0, 10.0), ("Y", 2): Signal("long", 95.0, 10.0),
            ("X", 2): Signal("long", 95.0, 10.0)}

    class OnLastDay(Scripted):
        def on_bar(self, bar, state):
            return super().on_bar(bar, state) if bar.session_date == last else None

    res = run_backtest(bars, OnLastDay(signals=sigs), RISK, NO_SLIP,
                       in_play=InPlayFilter(top_n=1, select_bar=2, min_rvol=1.5))
    (t,) = res.trades  # X at bar 0 is before selection; Y is not in play
    assert t.symbol == "X" and t.entry_time.time() == time(9, 30)


# --- strategy-managed exits ----------------------------------------------------

class Trailing(Scripted):
    defaults = {"signals": {}, "trail_to": None, "exit_after": None}

    def manage(self, bar, position, state):
        from app.strategies.base import EXIT

        if self.params["exit_after"] and position.bars_held >= self.params["exit_after"]:
            return EXIT
        return self.params["trail_to"]


def test_manage_can_only_tighten_stop():
    rows = [(100, 100.2, 99.8, 100)] * 3 + [(100, 100.2, 97.9, 99)] + flat(70, 99)
    sig = {("X", 0): Signal("long", 98.0, None)}
    res = run_backtest(make_bars("X", rows), Trailing(signals=sig, trail_to=99.0), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.exit_reason == "stop" and t.exit_price == 99.0  # trailed from 98 to 99
    res = run_backtest(make_bars("X", rows), Trailing(signals=sig, trail_to=90.0), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.exit_reason == "stop" and t.exit_price == 98.0  # a looser stop is ignored


def test_manage_exit_closes_at_next_open():
    rows = flat(10, 100) + [(101, 101.2, 100.8, 101)] * 64
    sig = {("X", 0): Signal("long", 95.0, None)}
    res = run_backtest(make_bars("X", rows), Trailing(signals=sig, exit_after=2), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.exit_reason == "strategy_exit" and t.exit_time.time() == time(9, 30)


def _drifting(symbol, daily_move, days=12):
    """Each session opens at 100 and moves `daily_move` (fraction) by 14:45."""
    from app.market.calendar import trading_days

    frames = []
    for d in trading_days(date(2026, 9, 1), date(2026, 10, 5))[:days]:
        rows = []
        for i in range(75):
            p = 100 * (1 + daily_move * min(i, 66) / 66)
            rows.append((p, p + 0.05, p - 0.05, p))
        frames.append(make_bars(symbol, rows, d))
    return pd.concat(frames, ignore_index=True)


def test_drift_pct_measures_past_market_hours_moves():
    f = add_features(_drifting("X", -0.01))
    last = f[f["session_date"] == f["session_date"].max()].iloc[0]
    assert last["drift_pct"] == pytest.approx(-1.0, abs=0.05)
    first = f[f["session_date"] == f["session_date"].min()].iloc[0]
    assert pd.isna(first["drift_pct"])  # no history yet


def test_drift_short_trades_the_weakest_drifter():
    from app.research.universe import InPlayFilter

    bars = pd.concat([_drifting("DOWN", -0.01), _drifting("FLAT", 0.0), _drifting("UP", 0.01)], ignore_index=True)
    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10)
    res = run_backtest(bars, build_strategy("drift_short"), RISK, NO_SLIP, in_play=flt)
    assert res.trades and {t.symbol for t in res.trades} == {"DOWN"}
    assert all(t.side == "short" and t.entry_time.time() == time(9, 20) for t in res.trades)
    assert res.metrics["net_pnl"] > 0


def test_market_gap_filter_skips_broad_gap_up_days():
    from app.research.universe import InPlayFilter, select_in_play

    bars = pd.concat([_drifting("DOWN", -0.01), _drifting("FLAT", 0.0)], ignore_index=True)
    frame = pd.concat([add_features(g) for _, g in bars.groupby("symbol")])
    last = frame["session_date"].max()
    frame.loc[frame["session_date"] == last, "gap_pct"] = 1.0  # everything opened 1% up
    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10)
    assert last in select_in_play(frame, flt)
    assert last not in select_in_play(frame, InPlayFilter(**{**flt.describe(), "max_market_gap_pct": 0.5}))


def test_market_gap_floor_skips_big_gap_down_days(monkeypatch):
    from app.config import settings
    from app.research.universe import InPlayFilter, select_in_play
    from app.trading.run import in_play_from_settings

    bars = pd.concat([_drifting("DOWN", -0.01), _drifting("FLAT", 0.0)], ignore_index=True)
    frame = pd.concat([add_features(g) for _, g in bars.groupby("symbol")])
    last = frame["session_date"].max()
    frame.loc[frame["session_date"] == last, "gap_pct"] = -0.5  # everything opened 0.5% down
    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10, max_market_gap_pct=0.0)
    assert last in select_in_play(frame, flt)
    assert last in select_in_play(frame, InPlayFilter(**{**flt.describe(), "min_market_gap_pct": -0.6}))
    assert last not in select_in_play(frame, InPlayFilter(**{**flt.describe(), "min_market_gap_pct": -0.3}))
    # the paper trader's screener reads the floor from TRADING_IN_PLAY_MIN_MARKET_GAP_PCT
    monkeypatch.setattr(settings, "trading_in_play_min_market_gap_pct", -0.3)
    assert in_play_from_settings().min_market_gap_pct == -0.3


def test_nifty_filter_trades_only_when_the_index_opened_down():
    from app.research.universe import InPlayFilter

    down = _drifting("DOWN", -0.01)
    index = _drifting("NIFTY 50", 0.0)
    days = sorted(index["session_date"].unique())
    # The index gaps up 1% on the last day; earlier days open flat at the previous close.
    last = index["session_date"] == days[-1]
    index.loc[last, ["open", "high", "low", "close"]] *= 1.01
    bars = pd.concat([down, index], ignore_index=True)
    base = dict(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10, market_symbol="NIFTY 50")
    res = run_backtest(bars, build_strategy("drift_short"), RISK, NO_SLIP, in_play=InPlayFilter(**base))
    traded = {t.session_date for t in res.trades}
    assert days[-1] in traded and all(t.symbol == "DOWN" for t in res.trades)  # the index itself is never traded
    res = run_backtest(bars, build_strategy("drift_short"), RISK, NO_SLIP,
                       in_play=InPlayFilter(**base, max_market_gap_pct=0.0))
    assert days[-1] not in {t.session_date for t in res.trades}


def test_drift_short_limit_entry_lapses_if_price_never_reaches_it():
    rows = [(100, 100.2, 99.8, 100)] + [(99.5, 99.9, 99.0, 99.5)] + flat(73, 99.5)
    res = run_backtest(make_bars("X", rows), build_strategy("drift_short"), RISK, NO_SLIP)
    assert res.trades == [] and res.skipped["limit_not_filled"] == 1
    res = run_backtest(make_bars("X", rows), build_strategy("drift_short", entry="market"), RISK, NO_SLIP)
    (t,) = res.trades
    assert t.entry_price == 99.5


def test_drift_short_limit_fills_at_limit_without_slippage():
    rows = [(100, 100.2, 99.8, 100)] + [(99.9, 100.4, 99.8, 100.1)] + flat(73, 100)
    res = run_backtest(make_bars("X", rows), build_strategy("drift_short"), RISK, CostModel(slippage_bps=10))
    (t,) = res.trades
    assert t.entry_price == 100.0 and t.slippage > 0  # entry at the limit; only the exit pays slippage
    assert t.slippage == pytest.approx(t.exit_price * 0.001 / 1.001 * t.qty, rel=1e-2)


def test_liquidity_filter_drops_thin_stocks():
    from app.research.universe import InPlayFilter, select_in_play

    thin = _drifting("THIN", -0.01)
    thin["volume"] = 10  # ~₹0 crore a day
    bars = pd.concat([thin, _drifting("LIQUID", -0.005)], ignore_index=True)
    bars.loc[bars["symbol"] == "LIQUID", "volume"] = 2_000_000  # ~₹150 crore a day at ₹100
    frame = pd.concat([add_features(g) for _, g in bars.groupby("symbol")])
    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10)
    last = frame["session_date"].max()
    assert select_in_play(frame, flt)[last] == ["THIN"]  # weakest drift wins without the filter
    assert select_in_play(frame, InPlayFilter(**{**flt.describe(), "min_turnover_cr": 30}))[last] == ["LIQUID"]


def test_drift_short_structure_stop_sits_above_the_first_candle():
    wide = [(100, 101.5, 99.8, 100)] + flat(74, 100)  # 9:15 candle high 101.5 -> stop 101.5 * 1.001
    (t,) = run_backtest(make_bars("X", wide), build_strategy("drift_short", stop="structure"), RISK, NO_SLIP).trades
    assert t.stop == pytest.approx(101.5 * 1.001)
    tiny = [(100, 100.1, 99.9, 100)] + flat(74, 100)  # high only 0.1% above close -> 1% minimum applies
    (t,) = run_backtest(make_bars("X", tiny), build_strategy("drift_short", stop="structure"), RISK, NO_SLIP).trades
    assert t.stop == pytest.approx(101.0)


def test_drift_short_locks_in_profit_after_a_close_0_8_percent_down():
    # short at 100 (09:20); the 09:25 bar closes 0.5% down: no lock yet, so the rally after it is held to the
    # time exit, at a loss
    rows = flat(2) + [(100, 100.1, 99.4, 99.5), (99.5, 100.9, 99.5, 100.8)] + flat(71, 100.8)
    (t,) = run_backtest(make_bars("X", rows), build_strategy("drift_short", stop_pct=2.0), RISK, NO_SLIP).trades
    assert t.exit_reason == "time_exit" and t.gross_pnl < 0
    # 0.9% down -> the stop goes to 99.6 and stays there after a close back above the trigger
    rows = flat(2) + [(100, 100.1, 99.0, 99.1), (99.1, 99.5, 99.1, 99.5), (99.5, 101, 99.5, 100.8)] + flat(70, 100.8)
    (t,) = run_backtest(make_bars("X", rows), build_strategy("drift_short"), RISK, NO_SLIP).trades
    assert t.exit_reason == "stop" and t.exit_price == pytest.approx(99.6) and t.gross_pnl > 0
    # the earlier two-step lock is still available as a parameter: 0.5% down moves the stop to 99.8
    rows = flat(2) + [(100, 100.1, 99.4, 99.5), (99.5, 101, 99.5, 100.8)] + flat(71, 100.8)
    (t,) = run_backtest(make_bars("X", rows), build_strategy("drift_short", lock_steps=[[0.4, 0.2], [0.8, 0.4]]), RISK,
                        NO_SLIP).trades
    assert t.exit_reason == "stop" and t.exit_price == pytest.approx(99.8)
    rows = flat(2) + [(100, 100.1, 99.0, 99.1), (99.1, 99.5, 99.1, 99.5), (99.5, 101, 99.5, 100.8)] + flat(70, 100.8)
    (t,) = run_backtest(make_bars("X", rows), build_strategy("drift_short", lock_steps=[], stop_pct=2.0), RISK,
                        NO_SLIP).trades
    assert t.exit_reason == "time_exit"  # without the lock it rides back up


def test_drift_short_skips_a_first_bar_closing_above_vwap():
    rows = [(99, 100.6, 99, 100.5)] + flat(74, 100.5)  # closes ~0.47% above its VWAP (typical price ~100.03)
    assert run_backtest(make_bars("X", rows), build_strategy("drift_short"), RISK, NO_SLIP).trades == []
    assert run_backtest(make_bars("X", rows), build_strategy("drift_short", max_vwap_ext_pct=None), RISK,
                        NO_SLIP).trades


def test_max_change_filter_skips_stocks_already_up_on_the_day():
    from app.research.universe import InPlayFilter, select_in_play

    bars = pd.concat([_drifting("DOWN", -0.01), _drifting("FLAT", 0.0)], ignore_index=True)
    frame = pd.concat([add_features(g) for _, g in bars.groupby("symbol")])
    last = frame["session_date"].max()
    up = (frame["session_date"] == last) & (frame["symbol"] == "DOWN")
    frame.loc[up, "close"] = frame.loc[up, "prev_close"] * 1.02  # DOWN is 2% above yesterday's close
    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10)
    assert select_in_play(frame, flt)[last] == ["DOWN"]
    assert last not in select_in_play(frame, InPlayFilter(**{**flt.describe(), "max_change_pct": 1.1}))


def test_require_red_bar_gives_the_slot_to_the_next_stock_with_a_red_selection_bar():
    from app.research.universe import InPlayFilter, select_in_play

    bars = pd.concat([_drifting("STEEP", -0.02), _drifting("MILD", -0.01)], ignore_index=True)
    frame = pd.concat([add_features(g) for _, g in bars.groupby("symbol")])
    last = frame["session_date"].max()
    sel_bar = (frame["session_date"] == last) & (frame["bar_index"] == 0)
    frame.loc[sel_bar & (frame["symbol"] == "MILD"), "close"] = 99.9  # red; STEEP's bar opens and closes at 100
    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10)
    assert select_in_play(frame, flt)[last] == ["STEEP"]  # the steadier drifter ranks first...
    assert select_in_play(frame, InPlayFilter(**{**flt.describe(), "require_red_bar": True}))[last] == ["MILD"]


def test_no_pick_reason_names_the_market_gap_or_the_tightest_filter():
    from app.research.universe import InPlayFilter, candidates, no_pick_reason

    bars = pd.concat([_drifting("DOWN", -0.01), _drifting("FLAT", 0.0)], ignore_index=True)
    frame = pd.concat([add_features(g) for _, g in bars.groupby("symbol")])
    last = frame["session_date"].max()
    rows = frame[(frame["session_date"] == last) & (frame["bar_index"] == 0)].copy()
    rows["gap_pct"] = 1.0  # everything opened 1% up
    gapped = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-0.10, max_market_gap_pct=0.0)
    assert candidates(rows, gapped).isna().all()
    assert no_pick_reason(rows, gapped) == \
        "the market (median stock gap) opened +1.00%; this strategy needs a market gap ≤ +0.00%"
    strict = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", max_drift_pct=-50)
    assert candidates(rows, strict).isna().all()
    assert no_pick_reason(rows, strict).startswith("no stock passed every filter (2 checked; drift ≤ -50%/day: 0 pass")


def test_stop_kind_tells_the_entry_stop_from_a_moved_one():
    from app.api_paper import stop_kind

    # long 10 @ 100, entry stop 98 (risk 20): stop left at 98, moved to 100.15 (breakeven), trailed to 99
    assert stop_kind("long", "100", "98", "20", 10) == "initial"
    assert stop_kind("long", "100", "100.15", "20", 10) == "locked_profit"
    assert stop_kind("long", "100", "99", "20", 10) == "trailed"
    assert stop_kind("short", "100", "102", "20", 10) == "initial"
    assert stop_kind("short", "100", "99.5", "20", 10) == "locked_profit"
    assert stop_kind("long", "100", None, "20", 10) is None


def test_market_day_return_filter_needs_the_index_below_its_open_at_selection():
    from app.research.universe import InPlayFilter, candidates, no_pick_reason

    def rows(index_close):
        return pd.DataFrame({
            "symbol": ["DOWN", "NIFTY 50"], "session_date": [date(2026, 11, 4)] * 2,
            "close": [99.0, index_close], "day_open": [100.0, 100.0], "gap_pct": [0.2, 0.3], "rvol": [1.0, 1.0],
            "drift_pct": [-0.3, 0.0], "prev_close": [99.8, 99.7], "vwap": [99.5, 100.0]})

    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="drift", market_symbol="NIFTY 50", max_market_day_return_pct=0.0)
    assert candidates(rows(99.9), flt).notna().tolist() == [True, False]  # index below its open: DOWN qualifies
    assert candidates(rows(100.2), flt).isna().all()
    assert "NIFTY 50 is +0.20% from its open" in no_pick_reason(rows(100.2), flt)


def test_drift_late_enters_only_on_the_1010_bar():
    from types import SimpleNamespace

    s = build_strategy("drift_late")
    bar = lambda i: SimpleNamespace(bar_index=i, close=100.0, high=100.3, vwap=100.0, prev_close=100.0,  # noqa: E731
                                    drift_pct=-0.3)
    assert s.on_bar(bar(0), {}) is None and s.on_bar(bar(12), {}) is None
    sig = s.on_bar(bar(11), {})
    assert sig.side == "short" and sig.limit_price == 100.0 and sig.target_r == 2.0
    assert sig.stop == pytest.approx(101.0)  # structure stop: at least 1% above the close
    assert s.on_bar(SimpleNamespace(**{**vars(bar(11)), "vwap": 99.9}), {}) is None  # above VWAP


def test_momentum_long_buys_a_strong_leader_on_the_1040_bar_only():
    from types import SimpleNamespace

    s = build_strategy("momentum_long")
    bar = lambda i, **kw: SimpleNamespace(**{**dict(bar_index=i, close=101.5, day_open=100.0, day_high=101.6,  # noqa: E731
                                               day_low=99.5, vwap=100.8, rvol=3.0), **kw})
    assert s.on_bar(bar(16), {}) is None and s.on_bar(bar(18), {}) is None
    sig = s.on_bar(bar(17), {})
    assert sig.side == "long" and sig.stop == pytest.approx(101.5 * 0.98) and sig.target_r is None and sig.score == 3.0
    assert s.on_bar(bar(17, close=100.3), {}) is None  # up only 0.3% from the open
    assert s.on_bar(bar(17, close=100.7, day_high=102.5), {}) is None  # low in the day's range
    assert s.on_bar(bar(17, vwap=101.6), {}) is None  # below VWAP
    trial = build_strategy("momentum_long", stop_pct=1.5, target_pct=5).on_bar(bar(17), {})
    assert trial.stop == pytest.approx(101.5 * 0.985) and trial.target_r == pytest.approx(5 / 1.5)
    v3 = build_strategy("momentum_long", skip_recent_drop_pct=0.3)
    assert v3.on_bar(bar(17, ret_3bars_pct=-0.3), {}) is None  # fell 0.3% over the last 15 minutes
    assert v3.on_bar(bar(17, ret_3bars_pct=-0.29), {}) is not None
    assert v3.on_bar(bar(17), {}) is not None  # no value (e.g. too few bars): no skip
    assert s.on_bar(bar(17, ret_3bars_pct=-2.0), {}) is not None  # off by default
    quiet = build_strategy("momentum_long", skip_quiet_range_pct=2.0)
    assert quiet.on_bar(bar(17, range3_pct=2.0), {}) is None  # the last 3 sessions averaged a 2% range
    assert quiet.on_bar(bar(17, range3_pct=2.01), {}) is not None
    assert quiet.on_bar(bar(17), {}) is not None  # no value (too little history): no skip
    assert s.on_bar(bar(17, range3_pct=0.5), {}) is not None  # off by default


def test_range3_pct_is_the_previous_three_sessions_average_range():
    bars = random_walk("X", date(2026, 8, 3), date(2026, 8, 12), seed=7)
    f = add_features(bars)
    days = list(f["session_date"].unique())
    d = bars.groupby("session_date").agg(h=("high", "max"), l=("low", "min"), c=("close", "last"))
    rng = (d["h"] - d["l"]) / d["c"] * 100
    assert f.loc[f["session_date"].isin(days[:3]), "range3_pct"].isna().all()
    got = f.loc[f["session_date"] == days[4], "range3_pct"]
    assert got.nunique() == 1 and got.iloc[0] == pytest.approx(rng.loc[days[1:4]].mean())


def test_ret_3bars_pct_is_the_last_three_bars_move():
    bars = random_walk("X", date(2026, 8, 3), date(2026, 8, 10), seed=7)
    f = add_features(bars)
    day = f[f["session_date"] == f["session_date"].iloc[-1]].reset_index(drop=True)
    assert day["ret_3bars_pct"].iloc[:2].isna().all()
    assert day["ret_3bars_pct"].iloc[17] == pytest.approx((day["close"].iloc[17] / day["open"].iloc[15] - 1) * 100)


def test_intraday_leader_screen():
    from app.research.universe import InPlayFilter, candidates

    rows = pd.DataFrame({
        "symbol": ["LEAD", "WEAK", "LOWRANGE", "BELOWVWAP"], "session_date": [date(2026, 11, 4)] * 4,
        "close": [101.5, 100.2, 100.7, 101.5], "day_open": [100.0] * 4, "day_high": [101.6, 100.3, 102.5, 101.6],
        "day_low": [99.5] * 4, "vwap": [100.8, 100.0, 100.5, 101.7], "gap_pct": [0.1] * 4, "rvol": [3.0] * 4,
        "prev_close": [99.9] * 4})
    flt = InPlayFilter(top_n=1, min_rvol=2.5, rank_by="rvol", min_day_return_pct=0.5, max_day_return_pct=6,
                       min_range_pos=0.7, min_close_vwap_pct=0)
    assert candidates(rows, flt).notna().tolist() == [True, False, False, False]


def test_order_fade_shorts_a_gap_up_on_the_first_bar_only():
    from types import SimpleNamespace

    s = build_strategy("order_fade")
    bar = lambda i, gap: SimpleNamespace(bar_index=i, close=204.0, gap_pct=gap)  # noqa: E731
    sig = s.on_bar(bar(0, 2.5), {})
    assert sig.side == "short" and sig.stop == pytest.approx(204.0 * 1.02) and sig.target_r is None
    assert sig.score == 2.5 and sig.limit_price is None
    assert s.on_bar(bar(1, 2.5), {}) is None  # only on the 09:15 bar
    assert s.on_bar(bar(0, 0.99), {}) is None and s.on_bar(bar(0, -3.0), {}) is None
    assert s.on_bar(bar(0, float("nan")), {}) is None  # no previous close
    assert s.needs_order_wins and not build_strategy("drift_short").needs_order_wins


def test_screener_news_list_limits_the_pick_to_listed_stocks():
    from app.research.universe import InPlayFilter, candidates

    rows = pd.DataFrame({"symbol": ["A", "B", "C"], "session_date": date(2026, 10, 5), "gap_pct": [3.0, 2.0, 1.5],
                         "close": 100.0, "day_open": 100.0, "rvol": 1.0})
    flt = InPlayFilter(top_n=1, min_rvol=0, rank_by="gap", min_signed_gap_pct=1.0)
    assert candidates(rows, flt).idxmax() == 0  # no list: the biggest gap
    listed = candidates(rows, InPlayFilter(top_n=1, min_rvol=0, rank_by="gap", min_signed_gap_pct=1.0,
                                           news_symbols=("B", "C")))
    assert pd.isna(listed[0]) and listed.idxmax() == 1
    none = candidates(rows, InPlayFilter(top_n=1, min_rvol=0, rank_by="gap", news_symbols=()))
    assert none.isna().all()  # an empty list means no stock, not "no check"


def test_overnight_order_wins_are_read_from_nse_announcements():
    from datetime import timedelta

    from app.market.news import order_wins, overnight_window, parse_time

    day = date(2026, 12, 8)
    since, until = overnight_window(day)
    assert (since.date(), since.time(), until.time()) == (date(2026, 12, 7), time(15, 30), time(9, 15))
    assert overnight_window(date(2026, 12, 7))[0].date() == date(2026, 12, 4)  # Monday: from Friday's close
    stamp = lambda t: t.strftime("%d-%b-%Y %H:%M:%S")  # noqa: E731
    row = lambda sym, desc, t, text="": {"symbol": sym, "desc": desc, "exchdisstime": stamp(t),  # noqa: E731
                                         "an_dt": stamp(t), "attchmntText": text}
    order, evening = "Bagging/Receiving of orders/contracts", since + timedelta(hours=3)
    rows = [
        row("AAA", order, evening), row("AAA", order, evening + timedelta(hours=1)),
        row("BBB", "Awarding of order(s)/contract(s)", until - timedelta(seconds=1)),
        row("CCC", order, since - timedelta(seconds=1)),  # during yesterday's session
        row("DDD", order, until),  # after today's open
        row("EEE", order, evening), row("EEE", "Financial Result Updates", evening),  # results too: left out
        row("FFF", order, evening), row("FFF", "Outcome of Board Meeting", evening, "Approved the financial results"),
        row("GGG", "Action(s) taken or orders passed", evening),  # a regulator's order, not an order win
        row("HHH", order, evening), row("HHH", "Outcome of Board Meeting", evening, "Fund raising approved"),
        {"symbol": "III", "desc": order, "exchdisstime": None, "an_dt": "not a date"},
    ]
    assert order_wins(rows, since, until) == {"AAA": evening, "BBB": until - timedelta(seconds=1), "HHH": evening}
    assert parse_time("08-Dec-2026 23:34:05").isoformat() == "2026-12-08T23:34:05+05:30"


def test_noise_breakout_can_skip_a_stock_that_was_very_volatile_yesterday():
    from types import SimpleNamespace

    bar = lambda **kw: SimpleNamespace(**{**dict(bar_index=5, close=103.0, day_open=100.2, prev_close=100.0,  # noqa: E731
                                                 noise_sigma=0.005, vwap=101.0, gap_pct=0.2, prev_high=105.0,
                                                 prev_low=100.0), **kw})
    assert build_strategy("noise_breakout").on_bar(bar(prev_high=130.0), {}) is not None  # off by default
    s = build_strategy("noise_breakout", skip_prev_range_pct=10)
    assert s.on_bar(bar(), {}).side == "long"  # yesterday's range was 5%
    assert s.on_bar(bar(prev_high=110.0), {}) is None  # 10%
    assert s.on_bar(bar(prev_high=None), {}) is not None  # no previous session: no skip


def test_symbol_checks_lists_failed_filters_per_stock():
    from app.research.universe import InPlayFilter, symbol_checks

    rows = pd.DataFrame({"symbol": ["AAA", "BBB", "CCC"], "gap_pct": [0.6, 2.0, 3.0], "rvol": [3.0, 1.2, 4.0],
                         "close": [100.0, 50.0, 20.0], "day_open": [100.0, 50.0, 20.0]})
    flt = InPlayFilter(min_rvol=2.5, min_signed_gap_pct=1.0, news_symbols=("AAA", "BBB", "ZZZ"))
    out = symbol_checks(rows, flt, flt.news_symbols)
    assert set(out) == {"AAA", "BBB"}  # ZZZ has no row (not in the pool)
    assert out["AAA"]["failed"] == ["gap ≥ 1%"]
    assert out["BBB"]["failed"] == ["rvol ≥ 2.5"]
    assert out["AAA"]["gap_pct"] == 0.6 and out["BBB"]["rvol"] == 1.2
