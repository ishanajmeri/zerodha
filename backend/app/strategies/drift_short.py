import math

from app.strategies.base import Signal, Strategy


class DriftShort(Strategy):
    """Short at the open of the session's second bar and hold to FORCE_EXIT_BY.

    Meant to run with the in-play screener ranking by intraday drift (rank_by="drift"): some stocks
    make their gains overnight and keep drifting lower during market hours, and the ones that did so
    most over recent sessions tend to keep doing it. The screener picks which stocks; this only
    times the entry and sets the protective stop.
    """

    key = "drift_short"
    version = "3"
    uses_indicators = False
    defaults = {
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
    }

    def on_bar(self, bar, state):
        if bar.bar_index != 0:
            return None
        p = self.params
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
