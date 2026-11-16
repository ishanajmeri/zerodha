from app.strategies.base import Signal, Strategy, is_missing, profit_lock_stop


class MomentumLong(Strategy):
    """Buy the day's heaviest-volume leader at 10:45 and ride it to the close, one trade a day.

    At the close of the entry bar (bar 17, 10:40-10:45) a stock qualifies when it is min_day_return_pct to
    max_day_return_pct above the day's open, in the top (1 - min_range_pos) of the day's range so far, and above
    VWAP. The screener ranks the qualifiers by relative volume (rvol >= TRADING_IN_PLAY_MIN_RVOL) and passes on
    the top one. Entry at the next bar's open; a stop_pct stop; once a bar closes breakeven_trigger_pct in profit
    the stop moves to entry + breakeven_offset_pct, and once one closes giveback_trigger_pct in profit it keeps
    all but giveback_pct of the best close's gain; otherwise held to FORCE_EXIT_BY (15:15). target_pct, when set,
    takes profit about that far above the entry (as target_pct / stop_pct times the initial risk).

    EXPERIMENTAL - paper only. Research on Kite 5m, ₹40k, Feb 2025-Nov 2026, settings chosen on 2025 only:
    97% of days, win 57%, +₹8.5k in 2025; 2026 (unseen) win 60%, +₹12.5k; max drawdown ₹7.2k. Fragile: it
    rests on the single top stock (top 2-3 ≈ break-even), on the 10:40-10:55 window (10:35 loses both years),
    and its 5 best days are most of the profit. Judge it on paper results before trusting it.
    Live it borrows capital (TRADING_SHARE_CAPITAL_WITH=noise_breakout,drift_short|drift_late): noise_breakout's
    or drift_short's, whichever has opened no position today. With all four traders on ₹80k: 74% of days,
    win 58.3%, 2025 +₹5.6k, 2026 +₹13.4k (noise's capital alone: 67% of days, +₹15.2k in all).
    On trial from 2026-11-17 (trader-momentum's TRADING_STRATEGY_PARAMS): stop_pct 1.5 with target_pct 5.
    Standalone research: 2026 +₹18.2k (defaults +₹7.6k) but 2025 +₹6.3k (defaults +₹7.8k), win 55%; an earlier
    entry (09:30-10:40) and every earlier exit (time, VWAP, trailing, small targets) lost in both years.
    """

    key = "momentum_long"
    version = "2"
    uses_indicators = False  # VWAP, day range and rvol come with the session context
    defaults = {
        "entry_bar": 17,
        "min_day_return_pct": 0.5,
        "max_day_return_pct": 6.0,
        "min_range_pos": 0.7,
        "stop_pct": 2.0,
        "target_pct": None,  # None = no profit target
        "breakeven_trigger_pct": 0.8,
        "breakeven_offset_pct": 0.25,
        "giveback_trigger_pct": 3.0,
        "giveback_pct": 35.0,
    }

    def on_bar(self, bar, state):
        p = self.params
        if bar.bar_index != p["entry_bar"]:
            return None
        vwap, day_open, hi, lo = (getattr(bar, k, None) for k in ("vwap", "day_open", "day_high", "day_low"))
        if is_missing(vwap, day_open, hi, lo) or hi <= lo:
            return None
        day_ret = (bar.close / day_open - 1) * 100
        if not p["min_day_return_pct"] <= day_ret <= p["max_day_return_pct"]:
            return None
        if (bar.close - lo) / (hi - lo) < p["min_range_pos"] or bar.close <= vwap:
            return None
        rvol = getattr(bar, "rvol", None)
        score = 0.0 if is_missing(rvol) else float(rvol)
        target_r = p["target_pct"] / p["stop_pct"] if p["target_pct"] else None
        return Signal("long", bar.close * (1 - p["stop_pct"] / 100), target_r, score,
                      {"day_return_pct": round(day_ret, 2), "rvol": score})

    def manage(self, bar, position, state):
        p = self.params
        return profit_lock_stop(position, bar.close, state, p["breakeven_trigger_pct"], p["breakeven_offset_pct"],
                                p["giveback_trigger_pct"], p["giveback_pct"])
