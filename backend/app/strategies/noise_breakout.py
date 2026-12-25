import math

from app.research.indicators import breakout_follow_through, noise_bands, noise_strength
from app.strategies.base import EXIT, Signal, Strategy, is_missing, profit_lock_stop

SESSION_OPEN_MIN = 9 * 60 + 15


class NoiseBreakout(Strategy):
    """Opening noise-band breakout (Zarattini, Aziz & Barbon 2024, "Beat the Market"), one trade a day.

    A stock's noise area is how far it usually is from the day's open by a given time (noise_sigma). At the
    close of the entry bar (bar 5, 09:40-09:45), a stock above max(open, prev close) x (1 + sigma) goes long,
    below min(open, prev close) x (1 - sigma) short. Score = distance beyond the band in sigmas.

    Only clear breakouts with follow-through trade: at least min_strength sigmas beyond the band (on most days
    only the strongest few stocks are), the entry bar closing at least min_vwap_ext_pct beyond VWAP, and
    the day opened more than min_trend_gap_pct beyond the previous close in the breakout's direction (a long
    needs a gap up, a short a gap down). Most of the losers were breakouts that hugged VWAP or went against
    the gap.

    Meant to run with the in-play screener ranking the same way (rank_by="noise", select_bar=6, top_n=1) and
    applying the same three filters, so the day's strongest breakout that passes them trades, and with
    FORCE_EXIT_BY=15:15.

    Exits: a stop_pct stop; every check_minutes from the open, the paper's trail (a long closes when a check
    bar closes below max(upper band, VWAP), a short above min(lower band, VWAP)); once a bar closes
    breakeven_trigger_pct in profit, the stop moves to entry + breakeven_offset_pct (a small locked-in profit
    after costs); and once a bar closes giveback_trigger_pct in profit, the stop keeps all but giveback_pct
    of the best close's gain, so a big winner can't round-trip to the band/VWAP check.
    Backtest on Kite 5m, ₹40k notional, trader-noise settings, Jan-Oct 2026: +₹27.2k after costs from 72
    trades in 205 sessions, win 70.8%, profit factor 2.8, max drawdown ₹2.5k (v2, every day's top breakout:
    +₹23.6k, win 42%, drawdown ₹6.9k). Mar-Dec 2025, not used to pick the settings: +₹8.1k, win 69.2%
    (v2 +₹1.4k). Nearby settings hold up (1.25-1.75% beyond VWAP: 65-72% win in 2026); a later lock
    (1.2% -> +0.5%) made more in 2026 (+₹33.4k) but won only 59.6% in 2025.

    skip_prev_range_pct (2026-12-09, set on trader-noise): no trade when the day's strongest breakout is in a stock
    whose previous session's high was that much or more above its low (10 = a 10% day). After such a day the noise
    band is stale and the breakout tends to fail. See trader-noise in docker-compose.yml for the backtest; it rests
    on about a dozen trades, so it is a weak rule.
    """

    key = "noise_breakout"
    version = "4"
    uses_indicators = False
    defaults = {
        "entry_bar": 5,
        "check_minutes": 30,
        "stop_pct": 2.0,
        # None = no filter
        "min_strength": 2.0,
        "min_vwap_ext_pct": 1.5,
        "min_trend_gap_pct": 0.0,
        # None = no breakeven stop
        "breakeven_trigger_pct": 0.8,
        "breakeven_offset_pct": 0.3,
        # None = no giveback stop
        "giveback_trigger_pct": 3.0,
        "giveback_pct": 30.0,
        # None = no check; e.g. 10: no entry if the previous session's high was 10% or more above its low
        "skip_prev_range_pct": None,
        # Average range over the three prior sessions, as a percentage of close.
        "max_range3_pct": None,
    }

    def on_bar(self, bar, state):
        if bar.bar_index != self.params["entry_bar"]:
            return None
        if is_missing(bar.day_open, bar.prev_close, bar.noise_sigma) or bar.noise_sigma <= 0:
            return None
        side, strength = noise_strength(bar.close, bar.day_open, bar.prev_close, bar.noise_sigma)
        if side == 0 or math.isnan(strength):
            return None
        p = self.params
        if is_missing(bar.vwap, bar.gap_pct):
            return None
        ext, trend_gap = breakout_follow_through(bar.close, bar.vwap, bar.gap_pct, side)
        if (p["min_strength"] is not None and strength < p["min_strength"]) or \
                (p["min_vwap_ext_pct"] is not None and not ext >= p["min_vwap_ext_pct"]) or \
                (p["min_trend_gap_pct"] is not None and not trend_gap > p["min_trend_gap_pct"]):
            return None
        prev_high, prev_low = getattr(bar, "prev_high", None), getattr(bar, "prev_low", None)
        if p["skip_prev_range_pct"] is not None and not is_missing(prev_high, prev_low) and prev_low > 0 and \
                (prev_high / prev_low - 1) * 100 >= p["skip_prev_range_pct"]:
            return None
        recent_range = getattr(bar, "range3_pct", None)
        if p["max_range3_pct"] is not None and (
                is_missing(recent_range) or recent_range > p["max_range3_pct"]):
            return None
        k = p["stop_pct"] / 100
        stop = bar.close * (1 - k) if side == 1 else bar.close * (1 + k)
        return Signal("long" if side == 1 else "short", stop, None, strength,
                      {"noise_sigma": float(bar.noise_sigma), "strength": round(strength, 3),
                       "vwap_ext_pct": round(float(ext), 3), "trend_gap_pct": round(float(trend_gap), 3)})

    def manage(self, bar, position, state):
        long = position.side == "long"
        p = self.params
        t = bar.ts.time()
        closes_at = t.hour * 60 + t.minute + 5
        if (closes_at - SESSION_OPEN_MIN) % p["check_minutes"] == 0 and \
                not is_missing(bar.vwap, bar.noise_sigma, bar.day_open, bar.prev_close):
            upper, lower = noise_bands(bar.day_open, bar.prev_close, bar.noise_sigma)
            if (long and bar.close < max(upper, bar.vwap)) or (not long and bar.close > min(lower, bar.vwap)):
                return EXIT
        return profit_lock_stop(position, bar.close, state, p["breakeven_trigger_pct"], p["breakeven_offset_pct"],
                                p["giveback_trigger_pct"], p["giveback_pct"])
