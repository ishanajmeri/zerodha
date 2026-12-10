from datetime import date, datetime, time, timedelta

import pandas as pd
import pytest

from app.market.calendar import IST
from app.research.costs import CostModel
from app.strategies.base import Signal, Strategy
from app.trading.candles import BarBuilder, bucket_start
from app.trading.execution import (
    DuplicateOrder,
    LiveExecutionDisabled,
    LiveExecutor,
    OrderManager,
    OrderRequest,
    PaperExecutor,
    build_executor,
)
from app.trading.feeds import replay_ticks
from app.trading.risk import RiskConfig
from app.trading.session import Account, Instrument, PaperSession
from tests.bars import make_bars, random_walk
from tests.memory_store import MemoryStore

DAY = date(2026, 10, 5)
NO_SLIP = CostModel(slippage_bps=0)


def at(h, m, s=0, d=DAY):
    return datetime(d.year, d.month, d.day, h, m, s, tzinfo=IST)


# --- candles -----------------------------------------------------------------

def test_buckets_align_to_session_open():
    assert bucket_start(at(9, 19, 59), 5) == at(9, 15)
    assert bucket_start(at(9, 20), 5) == at(9, 20)
    assert bucket_start(at(10, 44, 10), 15) == at(10, 30)


def test_bar_builder_ohlcv_and_rollover():
    b = BarBuilder(5)
    assert b.on_tick("X", 100, at(9, 15, 1), 1000) == []
    b.on_tick("X", 103, at(9, 16), 1300)
    b.on_tick("X", 99, at(9, 18), 1500)
    b.on_tick("X", 101, at(9, 19, 50), 1600)
    (bar,) = b.on_tick("X", 102, at(9, 20, 2), 1700)
    assert (bar.ts, bar.open, bar.high, bar.low, bar.close) == (at(9, 15), 100, 103, 99, 101)
    assert bar.volume == 600  # 1600 - 1000 baseline
    (bar2,) = b.flush(at(9, 25, 5))
    assert bar2.ts == at(9, 20) and bar2.volume == 100


def test_first_bar_uses_the_official_open_high_and_low():
    b = BarBuilder(5)
    # The feed's first tick is 100.5, but the exchange opened at 100 and has traded 99.5-104.
    b.on_tick("X", 100.5, at(9, 15, 1), 1000, 100, 100.5, 100)
    b.on_tick("X", 103, at(9, 16), 1300, 100, 104, 99.5)  # 104 and 99.5 traded between ticks
    (bar,) = b.on_tick("X", 102, at(9, 20, 2), 1700, 100, 104, 99.5)
    assert (bar.open, bar.high, bar.low, bar.close, bar.volume) == (100, 104, 99.5, 103, 300)  # volume as before
    # Later bars are built from ticks alone: the day's high and low are no longer this bar's.
    b.on_tick("X", 101, at(9, 22), 1900, 100, 104, 99.5)
    (bar2,) = b.flush(at(9, 25, 5))
    assert (bar2.open, bar2.high, bar2.low, bar2.close, bar2.volume) == (102, 102, 101, 101, 600)


def test_first_bar_ignores_day_figures_that_cannot_be_todays():
    b = BarBuilder(5)
    b.on_tick("X", 100.5, at(9, 15, 1), 1000, 90, 95, 88)  # yesterday's range: the tick is outside it
    (bar,) = b.flush(at(9, 20, 5))
    assert (bar.open, bar.high, bar.low) == (100.5, 100.5, 100.5)


def test_late_ticks_do_not_reopen_emitted_bars():
    b = BarBuilder(1, grace_seconds=0)
    b.on_tick("X", 100, at(9, 15, 10))
    assert len(b.flush(at(9, 16))) == 1
    assert b.on_tick("X", 50, at(9, 15, 59)) == []
    assert b.flush(at(9, 17)) == []


def test_replay_ticks_preserve_candles():
    bars = make_bars("X", [(100, 102, 99, 101, 500), (101, 101.5, 98, 98.5, 300)])
    bars["ts"] = bars["ts"].map(lambda t: t)  # keep tz-aware
    builder = BarBuilder(5, grace_seconds=0)
    out = []
    for t in replay_ticks(pd.DataFrame(bars), 5):
        out += builder.on_tick(t.symbol, t.price, t.ts, t.cum_volume)
    out += builder.flush(at(10, 0))
    assert [(b.open, b.high, b.low, b.close, b.volume) for b in out] == [(100, 102, 99, 101, 500),
                                                                          (101, 101.5, 98, 98.5, 300)]


# --- execution ---------------------------------------------------------------

def _req(**kw):
    base = dict(symbol="X", instrument_id=1, side="buy", position_side="long", qty=10, order_type="market",
                reference_price=100.0, idempotency_key="k1", purpose="entry")
    return OrderRequest(**{**base, **kw})


def test_paper_executor_slips_market_orders_and_not_limits():
    ex = PaperExecutor(CostModel(slippage_bps=10))
    assert ex.execute(_req(), at(10, 0)).price == pytest.approx(100.1)
    assert ex.execute(_req(side="sell", order_type="limit", limit_price=105.0), at(10, 0)).price == 105.0


def test_order_manager_refuses_duplicate_idempotency_key():
    om = OrderManager(PaperExecutor(NO_SLIP), MemoryStore())
    om.submit(_req(), at(10, 0))
    with pytest.raises(DuplicateOrder):
        om.submit(_req(), at(10, 1))


def test_live_executor_cannot_be_constructed():
    with pytest.raises(LiveExecutionDisabled):
        LiveExecutor()
    assert isinstance(build_executor(), PaperExecutor)


# --- session -----------------------------------------------------------------

class Scripted(Strategy):
    key, version, defaults = "scripted", "test", {"at": {}}

    def on_bar(self, bar, state):
        return self.params["at"].get((bar.symbol, bar.ts.to_pydatetime() if hasattr(bar.ts, "to_pydatetime") else bar.ts))


def make_session(signals, symbols=("X",), risk=None, store=None, allow_shorts=False, short_eligible=False):
    store = store or MemoryStore()
    instruments = {s: Instrument(s, i + 1, short_eligible) for i, s in enumerate(symbols)}
    risk = risk or RiskConfig(capital=20_000, risk_per_trade=50, max_daily_loss=200, max_open_positions=2)
    sess = PaperSession(Scripted(at=signals), instruments, risk, OrderManager(PaperExecutor(NO_SLIP), store), store,
                        "5m", NO_SLIP, allow_shorts=allow_shorts)
    return sess, store


def feed_bar(sess, symbol, start, o, h, l, c, v=1000):
    from app.trading.candles import Bar

    sess.on_bar(Bar(symbol, start, o, h, l, c, v))


def test_signal_fills_on_next_tick_then_hits_target():
    sess, store = make_session({("X", at(9, 30)): Signal("long", 99.0, 2.0)})
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    assert list(sess.pending) == ["X"]
    sess.on_tick("X", 100.0, at(9, 35, 1))
    pos = sess.open["X"]
    assert (pos.qty, pos.entry_price, pos.target) == (50, 100.0, 102.0)
    sess.on_tick("X", 101.0, at(9, 40))
    sess.on_tick("X", 102.3, at(9, 41))
    (t,) = store.trades
    assert t["reason"] == "target" and t["exit"] == 102.0 and t["gross"] == pytest.approx(100)
    assert not sess.open and sess.day_trades[DAY] == 1


def test_short_at_a_lower_band_lock_fills_on_the_first_tick_back_up():
    sess, store = make_session({("X", at(9, 30)): Signal("short", 97.0, 2.0)}, allow_shorts=True, short_eligible=True)
    feed_bar(sess, "X", at(9, 25), 100, 100.2, 99.8, 100)
    feed_bar(sess, "X", at(9, 30), 95, 95, 95, 95)  # pinned at the session low
    sess.on_tick("X", 95.0, at(9, 35, 1))  # still at the lock: no buyers
    sess.on_tick("X", 90.0, at(9, 36))  # band moved down
    assert not sess.open and list(sess.pending) == ["X"]
    sess.on_tick("X", 90.4, at(9, 37))  # first tick back up
    assert sess.open["X"].entry_price == 90.4


def test_short_at_a_lower_band_lock_expires_if_the_price_never_lifts():
    sess, store = make_session({("X", at(9, 30)): Signal("short", 97.0, 2.0)}, allow_shorts=True, short_eligible=True)
    feed_bar(sess, "X", at(9, 25), 100, 100.2, 99.8, 100)
    feed_bar(sess, "X", at(9, 30), 95, 95, 95, 95)
    sess.on_tick("X", 95.0, at(9, 35, 1))
    sess.on_tick("X", 90.0, at(9, 38))
    sess.on_clock(at(9, 40, 1))
    s = next(iter(store.signals.values()))
    assert not sess.open and s["status"] == "expired" and s["reason"] == "price_locked"


def test_long_is_not_held_back_by_a_lower_band_lock():
    sess, store = make_session({("X", at(9, 30)): Signal("long", 94.0, 2.0)})
    feed_bar(sess, "X", at(9, 25), 100, 100.2, 99.8, 100)
    feed_bar(sess, "X", at(9, 30), 95, 95, 95, 95)
    sess.on_tick("X", 95.0, at(9, 35, 1))
    assert sess.open["X"].entry_price == 95.0


def test_short_into_an_upper_band_lock_fills_at_once():
    # Pinned at one price since the open, above yesterday's close: an upper lock, where a short finds buyers.
    sess, store = make_session({("X", at(9, 15)): Signal("short", 112.0, 2.0)}, allow_shorts=True, short_eligible=True)
    feed_bar(sess, "X", at(15, 10) - timedelta(days=3), 100, 100.2, 99.8, 100)
    feed_bar(sess, "X", at(9, 15), 110, 110, 110, 110)
    sess.on_tick("X", 110.0, at(9, 20, 1))
    assert sess.open["X"].entry_price == 110.0


def test_stop_exits_at_market_tick():
    sess, store = make_session({("X", at(9, 30)): Signal("long", 99.0, 2.0)})
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    sess.on_tick("X", 100.0, at(9, 35, 1))
    sess.on_tick("X", 98.6, at(9, 36))  # gapped through 99
    assert store.trades[0]["reason"] == "stop" and store.trades[0]["exit"] == 98.6


def test_manual_exit_closes_only_the_requested_position_at_the_last_price():
    sigs = {("X", at(9, 30)): Signal("long", 99.0, 5.0), ("Y", at(9, 30)): Signal("long", 49.0, 5.0)}
    sess, store = make_session(sigs, symbols=("X", "Y"), risk=RiskConfig(capital=100_000, max_open_positions=5))
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    feed_bar(sess, "Y", at(9, 30), 50, 50.2, 49.9, 50)
    sess.on_tick("X", 100.0, at(9, 35, 1))
    sess.on_tick("Y", 50.0, at(9, 35, 1))
    assert sess.manual_exits(at(9, 40)) == 0 and set(sess.open) == {"X", "Y"}  # nothing requested yet
    sess.on_tick("X", 100.7, at(9, 41))
    store.exit_requested = {sess.open["X"].position_id: None}
    assert sess.manual_exits(at(9, 41, 30)) == 1
    assert set(sess.open) == {"Y"}
    assert store.trades[0]["symbol"] == "X" and store.trades[0]["reason"] == "manual_exit"
    assert store.trades[0]["exit"] == 100.7  # at market: the last tick (no slippage in this test)


def _long_x(stop=99.0):
    sess, store = make_session({("X", at(9, 30)): Signal("long", stop, 5.0)})
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    sess.on_tick("X", 100.0, at(9, 35, 1))
    return sess, store, sess.open["X"].position_id


def test_limit_exit_rests_until_price_reaches_it_then_fills_at_the_limit():
    sess, store, pid = _long_x()
    store.exit_requested = {pid: 101.0}
    assert sess.manual_exits(at(9, 40)) == 0 and "X" in sess.open  # pending: last 100 < 101
    sess.on_tick("X", 100.9, at(9, 41))
    assert "X" in sess.open
    sess.on_tick("X", 101.3, at(9, 42))  # traded through the limit
    assert "X" not in sess.open and not sess.exit_limits
    t = store.trades[0]
    assert t["reason"] == "manual_exit" and t["exit"] == 101.0


def test_marketable_limit_exit_fills_at_once_at_the_last_price():
    sess, store, pid = _long_x()
    sess.on_tick("X", 100.7, at(9, 40))
    store.exit_requested = {pid: 100.5}  # a sell limit below the market
    assert sess.manual_exits(at(9, 40, 30)) == 1
    assert store.trades[0]["exit"] == 100.7


def test_short_limit_exit_fills_when_price_falls_to_it():
    sess, store = make_session({("X", at(9, 30)): Signal("short", 101.0, 5.0)}, allow_shorts=True,
                               short_eligible=True)
    feed_bar(sess, "X", at(9, 30), 100, 100.2, 99.5, 100)
    sess.on_tick("X", 100.0, at(9, 35, 1))
    store.exit_requested = {sess.open["X"].position_id: 99.5}
    assert sess.manual_exits(at(9, 40)) == 0
    sess.on_tick("X", 99.6, at(9, 41))
    assert "X" in sess.open
    sess.on_tick("X", 99.4, at(9, 42))
    assert store.trades[0]["reason"] == "manual_exit" and store.trades[0]["exit"] == 99.5


def test_cancelled_or_changed_limit_exit_follows_the_latest_request():
    sess, store, pid = _long_x()
    store.exit_requested = {pid: 101.0}
    sess.manual_exits(at(9, 40))
    store.exit_requested = {pid: 102.0}  # raised
    sess.manual_exits(at(9, 40, 2))
    sess.on_tick("X", 101.5, at(9, 41))
    assert "X" in sess.open
    store.exit_requested = {}  # cancelled
    sess.manual_exits(at(9, 41, 2))
    sess.on_tick("X", 102.5, at(9, 42))
    assert "X" in sess.open and not sess.exit_limits


def test_stop_beats_a_pending_limit_exit():
    sess, store, pid = _long_x()
    store.exit_requested = {pid: 101.0}
    sess.manual_exits(at(9, 40))
    sess.on_tick("X", 98.9, at(9, 41))
    assert store.trades[0]["reason"] == "stop" and not sess.exit_limits


def test_force_exit_on_clock():
    sess, store = make_session({("X", at(14, 30)): Signal("long", 90.0, 5.0)})
    feed_bar(sess, "X", at(14, 30), 100, 100.5, 99.8, 100)
    sess.on_tick("X", 100.0, at(14, 35, 1))
    sess.on_tick("X", 100.4, at(14, 49))
    sess.on_clock(at(14, 50))
    assert store.trades[0]["reason"] == "time_exit" and store.trades[0]["exit"] == 100.4


def test_open_position_warning_before_force_exit():
    sess, store = make_session({("X", at(14, 30)): Signal("long", 90.0, 5.0)})
    feed_bar(sess, "X", at(14, 30), 100, 100.5, 99.8, 100)
    sess.on_tick("X", 100.0, at(14, 35, 1))
    sess.on_clock(at(14, 44, 59))
    assert not [e for e in store.risk_events if e["rule"] == "open_before_force_exit"]
    sess.on_clock(at(14, 45))
    sess.on_clock(at(14, 46))
    (warn,) = [e for e in store.risk_events if e["rule"] == "open_before_force_exit"]
    assert warn["severity"] == "warning" and "X" in warn["message"] and "14:50" in warn["message"]
    assert sess.open  # warning only; the exit still happens at 14:50


def test_no_exit_warning_when_flat():
    sess, store = make_session({})
    sess.on_clock(at(14, 45))
    assert not store.risk_events


def test_shorts_need_both_setting_and_eligibility():
    sig = {("X", at(9, 30)): Signal("short", 101.0, 2.0)}
    for allow, eligible in [(False, True), (True, False)]:
        sess, store = make_session(sig, allow_shorts=allow, short_eligible=eligible)
        feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
        assert not sess.pending
        (s,) = store.signals.values()
        assert s["status"] == "rejected" and s["reason"] == "short_not_permitted"
    sess, _ = make_session(sig, allow_shorts=True, short_eligible=True)
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    assert list(sess.pending) == ["X"]


def test_stale_data_blocks_new_entries():
    sess, store = make_session({("X", at(9, 30)): Signal("long", 99.0, 2.0)})
    sess.set_data_ok(False, at(9, 34), {})
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    assert not sess.pending
    assert next(iter(store.signals.values()))["reason"] == "stale_market_data"
    assert any(e["rule"] == "market_data" and e["severity"] == "critical" for e in store.risk_events)


def test_borrowed_capital_only_while_a_lender_is_idle():
    sig = {("X", at(10, 40)): Signal("short", 101.0, None)}
    sess, store = make_session(sig, allow_shorts=True, short_eligible=True)
    sess.share_capital_with = ("drift_short", "noise_breakout")
    store.other_traders_in = {"drift_short"}  # noise_breakout's capital is free today
    feed_bar(sess, "X", at(10, 40), 100, 100.5, 99.8, 100)
    assert list(sess.pending) == ["X"]

    sess, store = make_session(sig, allow_shorts=True, short_eligible=True)
    sess.share_capital_with = ("drift_short", "noise_breakout")
    store.other_traders_in = {"drift_short", "noise_breakout"}
    feed_bar(sess, "X", at(10, 40), 100, 100.5, 99.8, 100)
    assert not sess.pending
    assert next(iter(store.signals.values()))["reason"] == "capital_in_use"


def test_pooled_idle_capital_sizes_the_entry_on_every_idle_lender():
    """pool_idle_capital: both lenders idle -> capital and risk per trade double; one idle (or the flag off) -> single."""
    sig = {("X", at(10, 40)): Signal("long", 98.5, None)}
    risk = RiskConfig(capital=40_000, risk_per_trade=800, max_daily_loss=800, max_open_positions=1,
                      no_new_entries_after=time(15, 0), exit_warning_at=time(15, 10), force_exit_by=time(15, 15))
    for pool, in_use, qty in ((True, set(), 800), (True, {"drift_late"}, 400), (False, set(), 400)):
        sess, store = make_session(sig, risk=risk)
        sess.share_capital_with = ("drift_short|drift_late", "noise_breakout")
        sess.pool_idle_capital = pool
        store.other_traders_in = in_use
        feed_bar(sess, "X", at(10, 40), 100, 100.5, 99.8, 100)
        sess.on_tick("X", 100.0, at(10, 45, 1))
        assert sess.open["X"].qty == qty, (pool, in_use)  # ₹80k or ₹40k of a ₹100 stock (the stop would allow more)
        assert next(iter(store.signals.values()))["rationale"].get("capital_pools") == (2 if qty == 800 else None)


def test_compounding_sizes_on_the_account_equity_at_the_start_of_the_day():
    """Account: capital and risk times equity / starting capital, where equity counts the account's closed trades
    from `since` up to yesterday - not today's, not before `since`, not other strategies'."""
    sig = {("X", at(10, 40)): Signal("long", 98.5, None)}
    risk = RiskConfig(capital=125_000, risk_per_trade=2_500, max_daily_loss=2_500, max_open_positions=1,
                      no_new_entries_after=time(15, 0), exit_warning_at=time(15, 10), force_exit_by=time(15, 15))
    day = at(10, 40).date()
    since = day - timedelta(days=30)
    cases = (
        ([], 1250),                                                        # ₹1.25L of a ₹100 stock
        ([("drift_short", day - timedelta(days=3), 100_000),
          ("noise_breakout", day - timedelta(days=1), 25_000)], 1875),     # equity ₹3.75L -> x1.5
        ([("noise_breakout", day - timedelta(days=1), -50_000)], 1000),    # losses shrink it: x0.8
        ([("drift_short", day, 250_000),                                   # today's trade: not yet
          ("drift_short", since - timedelta(days=1), 250_000),             # before since: not counted
          ("other", day - timedelta(days=1), 250_000)], 1250),             # not in the account
    )
    for trades, qty in cases:
        sess, store = make_session(sig, risk=risk)
        sess.account = Account(250_000, ("drift_short", "noise_breakout", "momentum_long"), since)
        store.account_trades = trades
        feed_bar(sess, "X", at(10, 40), 100, 100.5, 99.8, 100)
        sess.on_tick("X", 100.0, at(10, 45, 1))
        assert sess.open["X"].qty == qty, trades
        assert sess.snapshot(at(10, 46))["equity_scale"] == qty / 1250


def test_compounding_multiplies_with_pooled_idle_capital():
    sig = {("X", at(10, 40)): Signal("long", 98.5, None)}
    risk = RiskConfig(capital=125_000, risk_per_trade=2_500, max_daily_loss=2_500, max_open_positions=1,
                      no_new_entries_after=time(15, 0), exit_warning_at=time(15, 10), force_exit_by=time(15, 15))
    sess, store = make_session(sig, risk=risk)
    sess.share_capital_with = ("drift_short|drift_late", "noise_breakout")
    sess.pool_idle_capital = True
    sess.account = Account(250_000, ("momentum_long",), at(10, 40).date() - timedelta(days=10))
    store.account_trades = [("momentum_long", at(10, 40).date() - timedelta(days=1), 125_000)]
    feed_bar(sess, "X", at(10, 40), 100, 100.5, 99.8, 100)
    sess.on_tick("X", 100.0, at(10, 45, 1))
    assert sess.open["X"].qty == 3750  # both pots (x2) on equity ₹3.75L (x1.5): ₹3.75L of a ₹100 stock


def test_account_starting_below_the_size_its_settings_are_written_for():
    """₹2.25L account, pots written for ₹2.5L: sizes x0.9 on day one, then follow equity / ₹2.5L."""
    sig = {("X", at(10, 40)): Signal("long", 98.5, None)}
    risk = RiskConfig(capital=125_000, risk_per_trade=2_500, max_daily_loss=2_500, max_open_positions=1,
                      no_new_entries_after=time(15, 0), exit_warning_at=time(15, 10), force_exit_by=time(15, 15))
    day = at(10, 40).date()
    for trades, qty in (([], 1125), ([("drift_short", day - timedelta(days=1), 50_000)], 1375)):
        sess, store = make_session(sig, risk=risk)
        sess.account = Account(225_000, ("drift_short",), day - timedelta(days=9), sized_for=250_000)
        store.account_trades = trades
        feed_bar(sess, "X", at(10, 40), 100, 100.5, 99.8, 100)
        sess.on_tick("X", 100.0, at(10, 45, 1))
        assert sess.open["X"].qty == qty, trades


def test_no_account_means_fixed_capital():
    sess, _ = make_session({})
    assert sess.equity_scale(at(10, 0).date()) == 1.0 and "equity_scale" not in sess.snapshot(at(10, 0))


def test_a_lender_shared_by_two_traders_is_in_use_once_either_trades():
    """A trader borrowing drift_short's capital, which drift_late also uses, lists it as "drift_short|drift_late"."""
    sig = {("X", at(10, 40)): Signal("short", 101.0, None)}
    for in_use, entered in (({"drift_late"}, True), ({"drift_late", "noise_breakout"}, False),
                            ({"drift_short", "noise_breakout"}, False), (set(), True)):
        sess, store = make_session(sig, allow_shorts=True, short_eligible=True)
        sess.share_capital_with = ("drift_short|drift_late", "noise_breakout")
        store.other_traders_in = in_use
        feed_bar(sess, "X", at(10, 40), 100, 100.5, 99.8, 100)
        assert bool(sess.pending) == entered, in_use


def test_pending_entry_expires_without_ticks():
    sess, store = make_session({("X", at(9, 30)): Signal("long", 99.0, 2.0)})
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    sess.on_clock(at(9, 45))
    assert not sess.pending and next(iter(store.signals.values()))["status"] == "expired"


def test_daily_loss_limit_stops_entries_and_logs_once():
    signals = {("X", at(9, 30) + timedelta(minutes=15 * i)): Signal("long", 99.0, 5.0) for i in range(6)}
    sess, store = make_session(signals, risk=RiskConfig(max_daily_loss=200, max_trades_per_day=10))
    for i in range(6):
        start = at(9, 30) + timedelta(minutes=15 * i)
        feed_bar(sess, "X", start, 100, 100.5, 99.8, 100)
        sess.on_tick("X", 100.0, start + timedelta(minutes=5, seconds=1))
        sess.on_tick("X", 98.9, start + timedelta(minutes=6))
    assert len(store.trades) == 4  # each loses ~₹55; the 5th entry is refused
    assert [e["rule"] for e in store.risk_events].count("daily_loss_limit") >= 1
    assert sum(1 for e in store.risk_events if e["severity"] == "warning") == 1


def test_restore_resumes_open_positions():
    store = MemoryStore()
    sess, _ = make_session({}, store=store)
    import uuid

    pid = uuid.uuid4()
    sess.restore({"positions": [{
        "id": pid, "signal_id": None, "symbol": "X", "instrument_id": 1, "side": "long", "quantity": 10,
        "average_entry_price": 100, "opened_at": at(9, 40), "stop_price": 99, "target_price": 102,
        "initial_risk": 10, "metadata": {"entry_fees": 1.0}, "session_date": DAY,
    }], "closed_trades": 2, "net": -30.0}, DAY)
    assert sess.day_trades[DAY] == 3 and sess.day_net[DAY] == -30.0 and store.adopted == [pid]
    sess.on_tick("X", 98.5, at(10, 0))
    assert store.trades[0]["reason"] == "stop"


def test_session_matches_engine_rules_on_random_data():
    """Replay random 1m candles through the live pipeline with a real strategy: rules hold."""
    from app.strategies import build_strategy

    hist = random_walk("X", date(2026, 9, 1), date(2026, 10, 2), seed=3)
    day_bars = random_walk("X", DAY, DAY, seed=4, price=float(hist["close"].iloc[-1]))
    store = MemoryStore()
    sess = PaperSession(build_strategy("drift_short"), {"X": Instrument("X", 1, short_eligible=True)},
                        RiskConfig(allow_shorts=True), OrderManager(PaperExecutor(), store), store, "5m", history=hist,
                        allow_shorts=True)
    builder = BarBuilder(5, grace_seconds=0)
    for t in replay_ticks(day_bars, 5):
        for bar in builder.flush(t.ts):
            sess.on_bar(bar)
        sess.on_clock(t.ts)
        for bar in builder.on_tick(t.symbol, t.price, t.ts, t.cum_volume):
            sess.on_bar(bar)
        sess.on_tick(t.symbol, t.price, t.ts)
    sess.on_clock(at(15, 30))
    assert not sess.open
    for t in store.trades:
        assert t["exit_time"].time() <= time(15, 30)


# --- session: stocks in play and strategy-managed stops ----------------------------

def _history(symbols, days=6, end=DAY):
    from app.market.calendar import trading_days

    frames = []
    for d in trading_days(end - timedelta(days=20), end - timedelta(days=1))[-days:]:
        for s in symbols:
            frames.append(make_bars(s, [(100, 100.2, 99.8, 100, 1000)] * 75, d))
    return pd.concat(frames, ignore_index=True)


def test_in_play_selection_gates_signals_until_all_bars_are_in():
    from app.research.universe import InPlayFilter

    store = MemoryStore()
    sigs = {("X", at(9, 15)): Signal("long", 98.0, 2.0), ("Y", at(9, 15)): Signal("long", 98.0, 2.0)}
    risk = RiskConfig(capital=20_000, risk_per_trade=50, max_daily_loss=200, max_open_positions=2)
    instruments = {s: Instrument(s, i + 1) for i, s in enumerate(("X", "Y"))}
    sess = PaperSession(Scripted(at=sigs), instruments, risk, OrderManager(PaperExecutor(NO_SLIP), store), store,
                        "5m", NO_SLIP, history=_history(("X", "Y")),
                        in_play=InPlayFilter(top_n=1, select_bar=1, min_rvol=1.5))
    feed_bar(sess, "Y", at(9, 15), 100, 100.5, 99.8, 100.3, v=1000)
    sess.on_clock(at(9, 20))  # X's bar is still inside BarBuilder's grace period: too early to select
    assert not sess.selection
    feed_bar(sess, "X", at(9, 15), 100, 100.5, 99.8, 100.3, v=8000)  # 8x normal opening volume
    assert not sess.pending  # waits for the selection
    sess.on_clock(at(9, 20, 5))
    assert list(sess.pending) == ["X"]
    assert any(e["rule"] == "in_play_selection" and "X" in e["message"] for e in store.risk_events)


def test_drift_short_selects_without_the_indicator_pass(monkeypatch):
    import app.trading.session as session_mod
    from app.research.universe import InPlayFilter
    from app.strategies import build_strategy

    def no_indicators(*a, **k):
        raise AssertionError("drift_short doesn't need add_features")

    monkeypatch.setattr(session_mod, "add_features", no_indicators)
    store = MemoryStore()
    instruments = {s: Instrument(s, i + 1, short_eligible=True) for i, s in enumerate(("X", "Y"))}
    sess = PaperSession(build_strategy("drift_short"), instruments, RiskConfig(allow_shorts=True),
                        OrderManager(PaperExecutor(NO_SLIP), store), store, "5m", NO_SLIP,
                        history=_history(("X", "Y"), days=12), allow_shorts=True,
                        in_play=InPlayFilter(top_n=1, min_rvol=2.0, rank_by="drift"))
    sess.prime_session(DAY)
    assert set(sess.day_context) == {("X", DAY), ("Y", DAY)}
    feed_bar(sess, "X", at(9, 15), 100, 100.5, 99.8, 100.3, v=8000)
    feed_bar(sess, "Y", at(9, 15), 100, 100.5, 99.8, 100.3, v=1000)
    sess.on_clock(at(9, 20, 5))
    assert sess.selection[DAY] == {"X"} and list(sess.pending) == ["X"]
    assert sess.pending["X"].limit == 100.3


def test_session_applies_strategy_trailing_stop():
    class Trail(Scripted):
        def manage(self, bar, position, state):
            return bar.close - 0.5

    store = MemoryStore()
    sigs = {("X", at(9, 30)): Signal("long", 98.0, None)}
    risk = RiskConfig(capital=20_000, risk_per_trade=50, max_daily_loss=200, max_open_positions=2)
    sess = PaperSession(Trail(at=sigs), {"X": Instrument("X", 1)}, risk, OrderManager(PaperExecutor(NO_SLIP), store),
                        store, "5m", NO_SLIP)
    feed_bar(sess, "X", at(9, 30), 100, 100.5, 99.8, 100)
    sess.on_tick("X", 100.0, at(9, 35, 1))
    feed_bar(sess, "X", at(9, 35), 100, 101.5, 100, 101.4)
    assert sess.open["X"].stop == pytest.approx(100.9)
    assert store.stop_updates and store.stop_updates[-1][1] == pytest.approx(100.9)
    sess.on_tick("X", 100.8, at(9, 41))
    assert store.trades[0]["reason"] == "stop"


def test_session_limit_entry_waits_for_price_then_lapses():
    store = MemoryStore()
    sig = Signal("short", 102.0, None, limit_price=100.0)
    risk = RiskConfig(capital=20_000, risk_per_trade=50, max_daily_loss=200, max_open_positions=2, allow_shorts=True)
    sess = PaperSession(Scripted(at={("X", at(9, 15)): sig}), {"X": Instrument("X", 1, short_eligible=True)}, risk,
                        OrderManager(PaperExecutor(CostModel(slippage_bps=10)), store), store, "5m", NO_SLIP,
                        allow_shorts=True)
    feed_bar(sess, "X", at(9, 15), 100, 100.2, 99.8, 100)
    sess.on_tick("X", 99.7, at(9, 20, 5))  # below the sell limit: no fill yet
    assert "X" in sess.pending and not sess.open
    sess.on_tick("X", 100.05, at(9, 21))   # trades through the limit: filled at the better tick price
    assert sess.open["X"].entry_price == 100.05 and sess.open["X"].slippage == 0

    store2 = MemoryStore()
    sess2 = PaperSession(Scripted(at={("X", at(9, 15)): sig}), {"X": Instrument("X", 1, short_eligible=True)}, risk,
                         OrderManager(PaperExecutor(), store2), store2, "5m", NO_SLIP, allow_shorts=True)
    feed_bar(sess2, "X", at(9, 15), 100, 100.2, 99.8, 100)
    sess2.on_tick("X", 99.7, at(9, 21))
    sess2.on_clock(at(9, 25, 1))
    assert not sess2.pending and not sess2.open
    (s,) = store2.signals.values()
    assert s["status"] == "expired" and s["reason"] == "limit_not_filled"


def test_kite_tick_timestamps_are_read_as_process_local_time():
    """KiteTicker uses datetime.fromtimestamp (naive local time); in Docker that is UTC, not IST."""
    from app.trading.feeds import tick_time

    epoch = datetime(2026, 10, 26, 9, 18, 21, tzinfo=IST).timestamp()
    naive_local = datetime.fromtimestamp(epoch)  # what the SDK hands us, whatever the machine's TZ
    assert tick_time(naive_local, at(10, 0)) == datetime(2026, 10, 26, 9, 18, 21, tzinfo=IST)
    assert tick_time(None, at(10, 0)) == at(10, 0)


def test_backfilled_bars_build_history_without_trading():
    sess, store = make_session({("X", at(9, 30)): Signal("long", 99.0, 2.0)})
    from app.trading.candles import Bar

    sess.on_bar(Bar("X", at(9, 30), 100, 100.5, 99.8, 100, 1000), actionable=False)
    assert not sess.pending and not store.signals
    assert sess.history["X"][-1]["ts"] == at(9, 30)


def test_live_loop_builds_the_pool_overnight(monkeypatch):
    from app.trading import run

    clock = [datetime(2026, 10, 23, 16, 0, tzinfo=IST)]  # Friday, after the close
    sleeps, built = [], []

    def sleep_until(target, status="sleeping", **_):
        sleeps.append((target, status))
        clock[0] = target

    def live_day(day):
        raise run.Stop

    monkeypatch.setattr(run.settings, "trading_universe", "liquid")
    monkeypatch.setattr(run, "now_ist", lambda: clock[0])
    monkeypatch.setattr(run, "_sleep_until", sleep_until)
    monkeypatch.setattr(run, "build_pool_overnight", lambda day: built.append((day, clock[0].time())))
    monkeypatch.setattr(run, "run_live_day", live_day)
    with pytest.raises(run.Stop):
        run.run_live_forever()
    monday = date(2026, 10, 26)
    assert built == [(monday, run.NIGHT_POOL_AT)]
    assert sleeps == [(datetime.combine(monday, run.NIGHT_POOL_AT, IST), "market_closed"),
                      (datetime.combine(monday, run.POOL_START, IST), "before_open")]


def test_pool_filter_uses_pool_settings_over_the_screeners(monkeypatch):
    from app.trading import run

    monkeypatch.setattr(run.settings, "trading_in_play_min_turnover_cr", 100.0)
    monkeypatch.setattr(run.settings, "trading_in_play_max_price", 5000.0)
    monkeypatch.setattr(run.settings, "pool_max_price", 20000.0)
    monkeypatch.setattr(run.settings, "pool_min_turnover_cr", None)
    flt = run.pool_filter_from_settings()
    assert flt.max_price == 20000.0  # POOL_MAX_PRICE
    assert flt.min_turnover_cr == 100.0  # unset POOL_ setting: the screener's own


def test_trader_that_does_not_build_the_pool_waits_for_it(monkeypatch):
    from app.market import pool
    from app.trading import run

    day = date(2026, 10, 30)
    clock = [datetime(2026, 10, 30, 8, 30, tzinfo=IST)]
    stored = {"pool": None}
    statuses = []

    def sleep_until(target, status="sleeping", **_):
        statuses.append(status)
        clock[0] = target
        if clock[0].time() >= time(8, 45):
            stored["pool"] = (day, ["AAA", "BBB"])  # the pool builder finished

    monkeypatch.setattr(run.settings, "trading_universe", "liquid")
    monkeypatch.setattr(run.settings, "trading_in_play_top", 1)
    monkeypatch.setattr(run.settings, "trading_builds_pool", False)
    monkeypatch.setattr(run, "now_ist", lambda: clock[0])
    monkeypatch.setattr(run, "_sleep_until", sleep_until)
    monkeypatch.setattr(pool, "latest_pool", lambda d: stored["pool"] or (date(2026, 10, 29), ["OLD"]))
    monkeypatch.setattr(pool, "build_pool", lambda *a, **k: pytest.fail("only the pool builder builds the pool"))
    assert run.trading_symbols(day, kite=object()) == ["AAA", "BBB"]
    assert set(statuses) == {"waiting_for_pool"}


def test_trader_that_does_not_build_the_pool_falls_back_after_0910(monkeypatch):
    from app.market import pool
    from app.trading import run

    clock = [datetime(2026, 10, 30, 9, 9, 50, tzinfo=IST)]

    def sleep_until(target, status="sleeping", **_):
        clock[0] = target

    monkeypatch.setattr(run.settings, "trading_universe", "liquid")
    monkeypatch.setattr(run.settings, "trading_in_play_top", 1)
    monkeypatch.setattr(run.settings, "trading_builds_pool", False)
    monkeypatch.setattr(run, "now_ist", lambda: clock[0])
    monkeypatch.setattr(run, "_sleep_until", sleep_until)
    monkeypatch.setattr(pool, "latest_pool", lambda d: (date(2026, 10, 29), ["OLD"]))
    assert run.trading_symbols(date(2026, 10, 30), kite=object()) == ["OLD"]


def test_trader_that_does_not_build_the_pool_skips_the_overnight_build(monkeypatch):
    from app.trading import run

    clock = [datetime(2026, 10, 23, 16, 0, tzinfo=IST)]
    built = []

    def sleep_until(target, status="sleeping", **_):
        clock[0] = target

    def live_day(day):
        raise run.Stop

    monkeypatch.setattr(run.settings, "trading_universe", "liquid")
    monkeypatch.setattr(run.settings, "trading_builds_pool", False)
    monkeypatch.setattr(run, "now_ist", lambda: clock[0])
    monkeypatch.setattr(run, "_sleep_until", sleep_until)
    monkeypatch.setattr(run, "build_pool_overnight", lambda day: built.append(day))
    monkeypatch.setattr(run, "run_live_day", live_day)
    with pytest.raises(run.Stop):
        run.run_live_forever()
    assert built == []


def test_none_in_the_environment_switches_a_filter_off(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("TRADING_IN_PLAY_MAX_DRIFT_PCT", "none")
    monkeypatch.setenv("TRADER_NAME", "trader-noise")
    s = Settings(_env_file=None)
    assert s.trading_in_play_max_drift_pct is None and s.trader_name == "trader-noise"


class _CatchUpSession:
    def __init__(self, symbols, picked=None, open_=(), market=None):
        from app.research.universe import InPlayFilter

        self.instruments = {s: object() for s in symbols}
        self.in_play = InPlayFilter(market_symbol=market) if picked is not None else None
        self.selection = {} if picked is None else {date(2026, 10, 29): set(picked)}
        self.open = {s: object() for s in open_}
        self.history, self.timeframe, self.minutes, self.fed = {}, "5m", 5, []

    def on_bar(self, bar, actionable=True):
        self.fed.append(bar.symbol)


def _stored_bars(symbols, day, upto):
    rows = []
    for s in symbols:
        ts = datetime.combine(day, time(9, 15), IST)
        while ts <= upto:
            rows.append({"symbol": s, "ts": pd.Timestamp(ts), "session_date": day, "open": 1.0, "high": 1.0,
                         "low": 1.0, "close": 1.0, "volume": 1})
            ts += timedelta(minutes=5)
    return pd.DataFrame(rows, columns=["symbol", "ts", "session_date", "open", "high", "low", "close", "volume"])


def _patch_catch_up(monkeypatch, stored_syms, day, last):
    from app.kite import historical
    from app.trading import run

    store = {"syms": set(stored_syms)}
    calls = []

    def backfill(kite, sym, tf, start, end, throttle=None):
        calls.append((sym, throttle))
        store["syms"].add(sym)

    monkeypatch.setattr(historical, "backfill_symbol", backfill)
    monkeypatch.setattr(run, "load_bars", lambda syms, tf, s, e: _stored_bars(
        [x for x in syms if x in store["syms"]], day, last))
    return calls


def test_catch_up_asks_kite_only_for_stocks_missing_from_the_db(monkeypatch):
    from app.trading import run

    day = date(2026, 10, 29)
    last = datetime(2026, 10, 29, 10, 0, tzinfo=IST)
    calls = _patch_catch_up(monkeypatch, ["A", "B"], day, last)  # another trader already stored A and B
    session = _CatchUpSession(["A", "B", "C", "D"])
    assert run._catch_up(object(), session, day, last)
    assert [s for s, _ in calls] == ["C", "D"]
    assert calls[0][1] is calls[1][1] is not None  # one shared throttle


def test_catch_up_after_a_freeze_only_backfills_todays_stocks(monkeypatch):
    from app.trading import run

    day = date(2026, 10, 29)
    last = datetime(2026, 10, 29, 10, 0, tzinfo=IST)
    calls = _patch_catch_up(monkeypatch, [], day, last)
    session = _CatchUpSession([f"S{i}" for i in range(50)] + ["NIFTY 50"], picked={"S1"}, open_=("S7",),
                              market="NIFTY 50")
    assert run._catch_up(object(), session, day, last)
    assert sorted(s for s, _ in calls) == ["NIFTY 50", "S1", "S7"]


def test_catch_up_does_not_wait_for_one_quiet_stock(monkeypatch):
    from app.trading import run

    day = date(2026, 10, 29)
    last = datetime(2026, 10, 29, 10, 0, tzinfo=IST)
    syms = [f"S{i}" for i in range(200)]
    _patch_catch_up(monkeypatch, syms[:-1], day, last)
    from app.kite import historical
    monkeypatch.setattr(historical, "backfill_symbol", lambda *a, **k: None)  # Kite has no bar for S199 either
    assert run._catch_up(object(), _CatchUpSession(syms), day, last)


def test_slow_work_in_the_loop_is_not_mistaken_for_a_frozen_host(monkeypatch):
    """2026-10-28: a minutes-long catch-up counted as a freeze, which started another catch-up, all day.
    Only a real gap between passes (host asleep) may count."""
    import threading

    from app.kite import auth, historical
    from app.trading import run

    day = date(2026, 10, 29)
    clock = [datetime(2026, 10, 29, 10, 0, 30, tzinfo=IST)]  # a mid-session start: a catch-up is due
    events, catch_ups, waits = [], [], [0]

    def advance(seconds):
        clock[0] += timedelta(seconds=seconds)

    class Ticks:
        def get(self, timeout):
            waits[0] += 1
            advance(90 if waits[0] == 400 else 0.5)  # one real host sleep, mid-run
            if waits[0] > 900:
                clock[0] = datetime.combine(day, run.LOOP_END, IST)
            raise run.queue.Empty

    class Feed:
        def __init__(self, *a):
            self.ticks, self.connected, self.failed = Ticks(), threading.Event(), threading.Event()
            self.connected.set()
            self.last_error, self.disconnects, self.last_disconnect_at = None, 0, None

        def start(self):
            pass

        def stop(self):
            pass

    class Store:
        run_id = None

        def live_state(self, d, key):
            return {}

        def system_event(self, component, event_type, *a):
            events.append(event_type)

        def heartbeat(self, *a):
            pass

        def finish_run(self, *a):
            pass

    class Session:
        minutes, hold_selection, last_tick_at, instruments, open = 5, False, {}, {}, {}
        strategy = type("S", (), {"key": "x"})

        def restore(self, *a):
            pass

        def prime_session(self, d):
            pass

        def set_data_ok(self, *a):
            pass

        def snapshot(self, now):
            return {}

    def slow_catch_up(*a):
        catch_ups.append(clock[0])
        advance(240)  # a whole-pool back-fill takes minutes
        return True

    def slow_flush(*a, **k):
        if clock[0].second < 1:
            advance(40)  # a candle close across hundreds of stocks

    monkeypatch.setattr(auth, "current_session", lambda: {"access_token": "t"})
    monkeypatch.setattr(auth, "authenticated_client", lambda: object())
    monkeypatch.setattr(historical, "backfill_symbol", lambda *a, **k: None)
    monkeypatch.setattr(run.settings, "trading_universe", "liquid")
    monkeypatch.setattr(run.settings, "trading_market_symbol", None)
    monkeypatch.setattr(run, "now_ist", lambda: clock[0])
    monkeypatch.setattr(run, "report", lambda *a, **k: None)
    monkeypatch.setattr(run, "trading_symbols", lambda d, kite=None: ["A"])
    monkeypatch.setattr(run, "PaperStore", Store)
    monkeypatch.setattr(run, "build_session", lambda *a, **k: (Session(), {}))
    monkeypatch.setattr(run, "KiteTickFeed", Feed)
    monkeypatch.setattr(run, "_catch_up", slow_catch_up)
    monkeypatch.setattr(run, "_flush", slow_flush)
    run.run_live_day(day)
    assert events.count("suspended") == 1  # the host sleep, not the catch-ups or the candle closes
    assert len(catch_ups) == 2  # the mid-session start, then the sleep: no chain of catch-ups


def test_account_capital_leaves_out_a_trader_on_borrowed_capital():
    from app.api_paper import _account_limits

    def limits(key, borrows):
        return {"strategy_key": key, "capital": 40000, "risk_per_trade": 400, "max_daily_loss": 800,
                "max_trades_per_day": 1, "max_open_positions": 1, "force_exit_by": "15:15", "borrows_capital": borrows}

    acct = _account_limits([limits("drift_short", False), limits("noise_breakout", False),
                            limits("drift_late", True)])
    assert acct["capital"] == 80000



# --- order_fade: the overnight order-win list ----------------------------------

def _fade_session(store, symbols=("X", "Y", "Z")):
    from app.research.universe import InPlayFilter
    from app.strategies import build_strategy

    instruments = {s: Instrument(s, i + 1, short_eligible=True) for i, s in enumerate(symbols)}
    risk = RiskConfig(capital=125_000, risk_per_trade=2_500, max_daily_loss=2_500, allow_shorts=True)
    return PaperSession(build_strategy("order_fade"), instruments, risk, OrderManager(PaperExecutor(NO_SLIP), store),
                        store, "5m", NO_SLIP, history=_history(symbols), allow_shorts=True,
                        in_play=InPlayFilter(top_n=1, min_rvol=0, rank_by="gap", min_signed_gap_pct=1.0))


def _fade_open(sess):
    feed_bar(sess, "X", at(9, 15), 102, 102.5, 101.5, 102)  # gapped up 2% (previous close 100)
    feed_bar(sess, "Y", at(9, 15), 103, 103.5, 102.5, 103)  # gapped up 3%
    feed_bar(sess, "Z", at(9, 15), 100.5, 100.6, 100.2, 100.4)  # gapped up 0.5%
    sess.on_clock(at(9, 20, 5))


def test_order_fade_shorts_the_biggest_gap_up_among_the_order_win_stocks():
    store = MemoryStore()
    sess = _fade_session(store)
    sess.prime_session(DAY)
    sess.set_news_symbols({"X": at(8, 30), "Z": at(8, 40)})  # Y gapped more but announced nothing
    _fade_open(sess)
    assert sess.selection[DAY] == {"X"} and list(sess.pending) == ["X"]
    sess.on_tick("X", 102.1, at(9, 20, 6))
    pos = sess.open["X"]
    assert pos.side == "short" and pos.stop == pytest.approx(102 * 1.02) and pos.target is None
    assert pos.qty == int(125_000 / 102.1)  # ₹2,500 of risk on a 2% stop is the whole pot


def test_order_fade_trades_nothing_until_the_order_win_list_arrives():
    store = MemoryStore()
    sess = _fade_session(store)
    assert sess.in_play.news_symbols == ()
    sess.prime_session(DAY)
    _fade_open(sess)
    assert sess.selection[DAY] == set() and not sess.pending
    event = next(e for e in store.risk_events if e["rule"] == "in_play_selection")
    assert "order win announced overnight: 0 pass" in event["message"]


def test_order_fade_cannot_run_without_the_screener():
    from app.strategies import build_strategy

    store = MemoryStore()
    with pytest.raises(ValueError, match="needs the screener"):
        PaperSession(build_strategy("order_fade"), {}, RiskConfig(), OrderManager(PaperExecutor(NO_SLIP), store), store)


def _wait_for(news, now):
    import time as systime

    for _ in range(200):  # the fetch runs in a background thread
        news.poll(now)
        if news._job is None:
            return
        systime.sleep(0.01)
    raise AssertionError("the background fetch never finished")


def test_order_win_list_is_fetched_before_the_open_and_again_just_after_it():
    from app.trading.news import OrderWinNews

    store = MemoryStore()
    sess = _fade_session(store)
    lists = iter([{"X": at(8, 30)}, {"X": at(8, 30), "Y": at(9, 14)}])
    news = OrderWinNews(sess, store, DAY, fetch=lambda day: next(lists))
    news.load(at(9, 0))
    assert sess.in_play.news_symbols == ("X",) and news.due == at(9, 15, 15)  # not complete before the open
    news.poll(at(9, 15, 10))
    assert news._job is None  # too early to ask again
    news.poll(at(9, 15, 16))
    _wait_for(news, at(9, 15, 17))
    assert sess.in_play.news_symbols == ("X", "Y") and news.due is None
    event = next(e for e in store.risk_events if e["rule"] == "order_wins")
    assert "2 stock(s), in the pool: X, Y" in event["message"]


def test_order_win_fetch_failures_retry_until_the_screener_picks():
    from app.trading.news import OrderWinNews

    def down(day):
        raise RuntimeError("NSE is down")

    store = MemoryStore()
    sess = _fade_session(store)
    news = OrderWinNews(sess, store, DAY, fetch=down)
    news.load(at(9, 0))
    assert sess.in_play.news_symbols == () and not news.loaded
    news.poll(at(9, 15, 16))
    _wait_for(news, at(9, 15, 17))
    assert news.due == at(9, 15, 37) and not store.risk_events  # tries again in 20 seconds
    news.poll(at(9, 20))
    _wait_for(news, at(9, 20, 1))
    assert news.due is None and sess.in_play.news_symbols == ()
    event = next(e for e in store.risk_events if e["rule"] == "order_wins_unavailable")
    assert event["severity"] == "warning" and "no order_fade trade today" in event["message"]


def _yielding_session(store, delay=10):
    """A trader that gives way to order_fade on shared capital (drift_short from 2026-12-09)."""
    sigs = {("X", at(9, 15)): Signal("short", 102.0, None, limit_price=100.0)}
    risk = RiskConfig(capital=20_000, risk_per_trade=50, max_daily_loss=200, allow_shorts=True)
    return PaperSession(Scripted(at=sigs), {"X": Instrument("X", 1, short_eligible=True)}, risk,
                        OrderManager(PaperExecutor(NO_SLIP), store), store, "5m", NO_SLIP, allow_shorts=True,
                        share_capital_with=("order_fade",), entry_delay_seconds=delay)


def test_delayed_entry_gives_way_when_the_other_trader_has_entered_meanwhile():
    store = MemoryStore()
    sess = _yielding_session(store)
    feed_bar(sess, "X", at(9, 15), 100.5, 100.6, 99.9, 100.0)
    assert list(sess.pending) == ["X"]  # order_fade has nothing on record yet at 09:20
    sess.on_tick("X", 100.2, at(9, 20, 4))
    assert not sess.open and list(sess.pending) == ["X"]  # held for 10 seconds
    store.other_traders_in = {"order_fade"}  # its entry went on record at 09:20:05
    sess.on_tick("X", 100.2, at(9, 20, 11))
    assert not sess.open and not sess.pending
    assert [s["reason"] for s in store.signals.values()] == ["capital_in_use"]


def test_delayed_entry_fills_after_the_delay_when_the_capital_is_still_free():
    store = MemoryStore()
    sess = _yielding_session(store)
    feed_bar(sess, "X", at(9, 15), 100.5, 100.6, 99.9, 100.0)
    sess.on_tick("X", 100.2, at(9, 20, 4))
    assert not sess.open
    sess.on_tick("X", 100.1, at(9, 20, 10))
    assert sess.open["X"].entry_price == 100.1  # the limit (100) or better, at the first tick after the delay
