from types import SimpleNamespace

import pytest

from app.strategies import build_strategy


def test_drift_rise_filter_is_optional_and_applies_after_ranking():
    bar = SimpleNamespace(bar_index=0, open=100, close=100.4)
    assert build_strategy("drift_short").on_bar(bar, {})
    guarded = build_strategy("drift_short", max_signal_rise_pct=0.3)
    assert guarded.on_bar(bar, {}) is None
    bar.close = 100.3
    assert guarded.on_bar(bar, {})
    assert build_strategy("drift_late").params["max_signal_rise_pct"] is None


def test_momentum_limit_uses_completed_bar_close():
    bar = SimpleNamespace(bar_index=17, day_open=100, close=102, day_low=99, day_high=102.1, vwap=101)
    original = build_strategy("momentum_long").on_bar(bar, {})
    limit = build_strategy("momentum_long", limit_at_close=True).on_bar(bar, {})
    assert original.limit_price is None
    assert limit.limit_price == 102
    assert (limit.stop, limit.target_r) == (original.stop, original.target_r)


@pytest.mark.parametrize("recent,allowed", [(5, True), (5.01, False), (float("nan"), False)])
def test_breakout_range_cap(recent, allowed):
    bar = SimpleNamespace(bar_index=5, day_open=100, prev_close=99, close=105,
                          vwap=102, noise_sigma=.01, gap_pct=1, range3_pct=recent)
    assert build_strategy("noise_breakout").on_bar(bar, {})
    capped = build_strategy("noise_breakout", max_range3_pct=5)
    assert bool(capped.on_bar(bar, {})) == allowed
