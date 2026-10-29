import math

from app.research.indicators import noise_bands, noise_strength
from app.strategies.base import EXIT, Signal, Strategy, is_missing

SESSION_OPEN_MIN = 9 * 60 + 15


class NoiseBreakout(Strategy):
    """Opening noise-band breakout (Zarattini, Aziz & Barbon 2024, "Beat the Market"), one trade a day.

    A stock's noise area is how far it usually is from the day's open by a given time (noise_sigma). At the
    close of the entry bar (bar 5, 09:40-09:45), a stock above max(open, prev close) x (1 + sigma) goes long,
    below min(open, prev close) x (1 - sigma) short. Score = distance beyond the band in sigmas.

    Meant to run with the in-play screener ranking the same way (rank_by="noise", select_bar=6, top_n=1),
    so only the day's strongest breakout trades, and with FORCE_EXIT_BY=15:15.

    Exits: a stop_pct stop; every check_minutes from the open, the paper's trail (a long closes when a check
    bar closes below max(upper band, VWAP), a short above min(lower band, VWAP)); and once a bar closes
    breakeven_trigger_pct in profit, the stop moves to entry + breakeven_offset_pct (about the costs).
    Backtest on Kite 5m, Jan 2025-Oct 2026, ₹40k notional: +₹22.0k after costs, win 41.6%, but 2025 was
    flat (+₹0.7k) and the profit comes from a few large winners.
    """

    key = "noise_breakout"
    version = "1"
    uses_indicators = False
    defaults = {
        "entry_bar": 5,
        "check_minutes": 30,
        "stop_pct": 2.0,
        # None = no breakeven stop
        "breakeven_trigger_pct": 1.5,
        "breakeven_offset_pct": 0.15,
    }

    def on_bar(self, bar, state):
        if bar.bar_index != self.params["entry_bar"]:
            return None
        if is_missing(bar.day_open, bar.prev_close, bar.noise_sigma) or bar.noise_sigma <= 0:
            return None
        side, strength = noise_strength(bar.close, bar.day_open, bar.prev_close, bar.noise_sigma)
        if side == 0 or math.isnan(strength):
            return None
        k = self.params["stop_pct"] / 100
        stop = bar.close * (1 - k) if side == 1 else bar.close * (1 + k)
        return Signal("long" if side == 1 else "short", stop, None, strength,
                      {"noise_sigma": float(bar.noise_sigma), "strength": round(strength, 3)})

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
        trigger = p["breakeven_trigger_pct"]
        if trigger is not None:
            gain = (bar.close / position.entry_price - 1) * 100 * (1 if long else -1)
            if gain >= trigger:
                off = p["breakeven_offset_pct"] / 100
                return position.entry_price * (1 + off) if long else position.entry_price * (1 - off)
        return None
