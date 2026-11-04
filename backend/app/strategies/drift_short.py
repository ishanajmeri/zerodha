import math

from app.strategies.base import Signal, Strategy, is_missing


class DriftShort(Strategy):
    """Short at the open of the session's second bar and hold to FORCE_EXIT_BY.

    Meant to run with the in-play screener ranking by intraday drift (rank_by="drift"): some stocks
    make their gains overnight and keep drifting lower during market hours, and the ones that did so
    most over recent sessions tend to keep doing it. The screener picks which stocks; this only
    times the entry and sets the protective stop.

    v4 skips a stock whose first bar closes more than max_vwap_ext_pct above its VWAP (already bouncing)
    or more than max_change_pct above the previous close (already rallying), the two kinds of entry that
    lost most often. The screener applies the same two checks (TRADING_IN_PLAY_MAX_VWAP_EXT_PCT,
    TRADING_IN_PLAY_MAX_CHANGE_PCT), so the next drifter takes the slot. And it locks in profit in steps:
    once a bar closes trigger% in profit, the stop moves to entry - keep% (see lock_steps). Most drift
    shorts that go 0.4% our way and then lose came back through the entry; now they end slightly up.
    Backtest on Kite 5m, Feb 2025-Oct 2026, .env settings (liquid pool, top 5, ₹40k, ₹400 risk, 2R
    target, 13:30 exit), after costs: 340 trades, win 70.6%, +₹12.0k, max drawdown ₹3.7k
    (v3: 334 trades, win 48.8%, +₹8.6k, drawdown ₹7.2k). 2025: win 71%, +₹8.0k; 2026: win 71%, +₹3.9k
    (v3 +₹3.1k / +₹5.6k). Nearby settings (VWAP 0.25-0.4%, change 0.75-1.5%, second step 0.6-1.0%)
    all give 69-71% and +₹10-13k; a 0.3% first step wins 73% but makes +₹7.8k.
    """

    key = "drift_short"
    version = "4"
    uses_indicators = False
    defaults = {
        # the bar whose close triggers the entry: 0 = the 09:15 bar (signal at 09:20), 11 = the 10:10 bar (10:15).
        # The screener must select after entry_bar + 1 bars (TRADING_IN_PLAY_BAR).
        "entry_bar": 0,
        # entry "limit": sell limit at the first bar's close, valid for the next bar only (no chase);
        # "market": sell at the next bar's open.
        "entry": "limit",
        # stop "pct": stop_pct above the first bar's close.
        # stop "structure": just above the first bar's high (+structure_buffer_pct), but at least
        # min_stop_pct above its close, so a tiny opening candle doesn't give a stop inside the noise.
        "stop": "pct",
        "stop_pct": 2.0,
        "structure_buffer_pct": 0.1,
        "min_stop_pct": 1.0,
        # take profit at target_r × the initial risk; None = hold to FORCE_EXIT_BY.
        "target_r": None,
        # skip when the first bar closes more than this % above VWAP / above the previous close; None = no check
        "max_vwap_ext_pct": 0.25,
        "max_change_pct": 1.1,
        # [[trigger %, keep %], ...]: once a bar closes trigger% in profit, the stop moves to keep% in profit
        # (above the ~0.16% round-trip costs on ₹40k, so a locked trade still nets a win). [] = no lock.
        "lock_steps": [[0.4, 0.2], [0.8, 0.4]],
    }

    def on_bar(self, bar, state):
        if bar.bar_index != self.params["entry_bar"]:
            return None
        p = self.params
        vwap, prev_close = getattr(bar, "vwap", None), getattr(bar, "prev_close", None)
        if p["max_vwap_ext_pct"] is not None and not is_missing(vwap) and \
                (bar.close / vwap - 1) * 100 > p["max_vwap_ext_pct"]:
            return None
        if p["max_change_pct"] is not None and not is_missing(prev_close) and \
                (bar.close / prev_close - 1) * 100 > p["max_change_pct"]:
            return None
        if p["stop"] == "structure":
            stop = max(bar.high * (1 + p["structure_buffer_pct"] / 100), bar.close * (1 + p["min_stop_pct"] / 100))
        else:
            stop = bar.close * (1 + p["stop_pct"] / 100)
        limit = bar.close if p["entry"] == "limit" else None
        drift = getattr(bar, "drift_pct", None)
        # Score: the steadier the past drift down, the higher. When several entries fill on the same candle
        # and only some trade slots are left, the highest score is taken first.
        score = 0.0 if drift is None or math.isnan(drift) else -float(drift)
        return Signal("short", stop, p["target_r"], score, {"drift_pct": drift}, limit_price=limit)

    def manage(self, bar, position, state):
        gain = (1 - bar.close / position.entry_price) * 100  # a short's % profit at this close
        keep = None
        for trigger, kept in self.params["lock_steps"]:
            if gain >= trigger:
                keep = kept if keep is None else max(keep, kept)
        # The stop only ever tightens (backtester and paper session both keep the tighter one), so an earlier,
        # higher step stays in force after the price comes back.
        return None if keep is None else position.entry_price * (1 - keep / 100)


class DriftLate(DriftShort):
    """drift_short's fallback entry at 10:15, on drift_short's capital, for days drift_short made no trade.

    Same short, stop, target and profit lock as drift_short, entered at the close of the 10:10 bar. Run it
    with the screener selecting after 12 bars (TRADING_IN_PLAY_BAR=12), only when NIFTY is below its open then
    (TRADING_IN_PLAY_MAX_MARKET_DAY_RETURN_PCT=0, no opening-gap filter), the stock at or below VWAP
    (TRADING_IN_PLAY_MAX_VWAP_EXT_PCT=0), and TRADING_SHARE_CAPITAL_WITH=drift_short so it never trades on a day
    drift_short has opened a position.
    Backtest on Kite 5m, Feb 2025-Oct 2026, drift_short's .env risk (₹40k, ₹400 risk, 2R, 13:30 exit), after
    costs: on the days drift_short made no trade, 180 trades, win 66%, +₹3.8k (2025 +₹3.1k, 2026 +₹0.7k);
    with drift_short, +₹15.9k (alone +₹12.1k), max drawdown ₹5.3k (₹3.7k). Every 10:15 variant tried
    (VWAP cap 0 / 0.25%, NIFTY below its open / the previous close / its open - 0.2%) added +₹2.2-3.8k; the
    same entry on any market day, or at 11:15, did not pay.
    """

    key = "drift_late"
    version = "1"
    # drift_short as it trades live (.env TRADING_STRATEGY_PARAMS), entered at 10:15 and only at or below VWAP.
    defaults = {**DriftShort.defaults, "entry_bar": 11, "stop": "structure", "target_r": 2.0,
                "max_vwap_ext_pct": 0.0}
