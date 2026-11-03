from app.strategies.base import Signal, Strategy, is_missing, profit_lock_stop


class LaggardShort(Strategy):
    """Short the day's heaviest-volume loser at 10:45 and let the selling continue, one trade a day.

    At the close of the entry bar (bar 17, 10:40-10:45) a stock qualifies when it is at least min_drop_pct
    below the day's open, in the bottom max_range_pos of the day's range so far, and at least
    min_below_vwap_pct below VWAP: sellers have been in control all morning and still are. Score = relative
    volume, so among several the one with the heaviest selling trades.

    Meant to run with the in-play screener ranking by rvol and applying the same three filters
    (rank_by="rvol", select_bar=18, top_n=1, max_day_return_pct, max_range_pos, max_vwap_ext_pct), and with
    FORCE_EXIT_BY=15:15. Holding to the close beat exiting at 12:30-14:30 in both years.

    Exits: a stop_pct stop; once a bar closes breakeven_trigger_pct in profit, the stop moves to entry -
    breakeven_offset_pct; once one closes giveback_trigger_pct in profit, it keeps all but giveback_pct of the
    best close's gain.
    Backtest on Kite 5m, ₹40k notional: Jan-Oct 2026 128 trades, win 66.4%, +₹11.5k after costs, max
    drawdown ₹5.7k; Mar-Dec 2025 88 trades, win 68.2%, +₹10.1k, drawdown ₹4.0k. Picked from a search over
    both years (no untouched year left), so the settings sit in the middle of a stable region: down 2.5-3%,
    bottom 15-35% of the range and 1.5% below VWAP were profitable in every half-year; 2% below VWAP was not.
    Of the late-morning setups tried (VWAP pullbacks, first-hour range breakouts, fading stretched moves,
    gap reversals, long relative strength), only shorting the weakest stocks made money in both years.
    """

    key = "laggard_short"
    version = "1"
    uses_indicators = False
    defaults = {
        "entry_bar": 17,
        "min_drop_pct": 3.0,
        "max_range_pos": 0.25,
        "min_below_vwap_pct": 1.5,
        "stop_pct": 1.5,
        # None = no breakeven stop
        "breakeven_trigger_pct": 0.8,
        "breakeven_offset_pct": 0.3,
        # None = no giveback stop
        "giveback_trigger_pct": 3.0,
        "giveback_pct": 30.0,
    }

    def on_bar(self, bar, state):
        p = self.params
        if bar.bar_index != p["entry_bar"]:
            return None
        if is_missing(bar.day_open, bar.day_high, bar.day_low, bar.vwap) or bar.day_high <= bar.day_low:
            return None
        drop = (1 - bar.close / bar.day_open) * 100
        range_pos = (bar.close - bar.day_low) / (bar.day_high - bar.day_low)
        below_vwap = (1 - bar.close / bar.vwap) * 100
        if drop < p["min_drop_pct"] or range_pos > p["max_range_pos"] or below_vwap < p["min_below_vwap_pct"]:
            return None
        rvol = 0.0 if is_missing(bar.rvol) else float(bar.rvol)
        return Signal("short", bar.close * (1 + p["stop_pct"] / 100), None, rvol,
                      {"drop_pct": round(drop, 3), "range_pos": round(range_pos, 3),
                       "below_vwap_pct": round(below_vwap, 3), "rvol": round(rvol, 3)})

    def manage(self, bar, position, state):
        p = self.params
        return profit_lock_stop(position, bar.close, state, p["breakeven_trigger_pct"], p["breakeven_offset_pct"],
                                p["giveback_trigger_pct"], p["giveback_pct"])
