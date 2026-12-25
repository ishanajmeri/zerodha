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
    TRADING_IN_PLAY_MAX_CHANGE_PCT), so the next drifter takes the slot. And it locks in profit: once a
    bar closes trigger% in profit, the stop moves to entry - keep% (see lock_steps).

    v5 locks only after a close 0.8% in profit (stop to -0.4%). v4 also had a first step at 0.4% (stop to
    -0.2%), which won 70% of the time but turned winners into ~₹25 trades: in paper, 6-18 Nov 2026, all four
    v4 trades ended on it for +₹14 to +₹39. Backtest on Kite 5m, Feb 2025-17 Nov 2026, .env settings (liquid
    pool, ₹40k, ₹400 risk, 2R target, 13:30 exit), after costs, trading only the top-ranked candidate (top 1,
    one trade a day, as .env does from 2026-11-18): 185 trades, win 61.6%, +₹9.1k, max drawdown ₹3.4k
    (2025 +₹7.1k, 2026 +₹2.0k); v4's two steps: win 69.2%, +₹5.6k (2025 +₹6.9k, 2026 -₹1.3k); no lock, with
    5 candidates: win 47%, +₹8.8k against +₹13.1k for the single step. Since July 2026 every variant is flat
    or losing (v5 top 1: -₹34 over 42 trades).

    Why only the top candidate: with 5 candidates and one or two trade slots, the backtester gives the capital
    to the best-ranked stock whose limit filled, while a live session gives it to whichever fills first. Top 5,
    one trade: +₹11.5k when the best-ranked fill takes it, -₹2.7k when the worst-ranked does.

    v6 (2026-11-19) changes no code here, only the screener: no trade on a day NIFTY opened more than 0.3% down
    (TRADING_IN_PLAY_MIN_MARKET_GAP_PCT=-0.3; it still has to open at or below the previous close). After a big
    gap-down the market tends to bounce, and those days lost money. Same backtest, Feb 2025-19 Nov 2026: 113
    trades instead of 187, win 66.4% (62.0%), +₹11.9k (+₹9.7k), ₹105 a trade (₹52), max drawdown ₹2.6k (₹3.4k);
    2025 +₹6.7k, 2026 +₹5.1k. Every floor from -0.6% to -0.25% beat no floor (+₹11.3k to +₹13.6k); -0.2% and
    tighter cut winners too (+₹5.5k to +₹9.8k). With drift_late trading the skipped days: +₹16.0k vs +₹14.3k.

    From 2026-12-09 it shares its pot with order_fade, which has first call (settings on `trader` in
    docker-compose.yml): no drift_short trade on a day order_fade has entered. A scan of 26 entry measures the
    same day (previous-day and 5-day return, distance from the 20-day high, first-bar shape, volume, NIFTY, news,
    weekday, the stock's last trade) found nothing beyond chance, so the rules here are unchanged.
    """

    key = "drift_short"
    version = "6"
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
        # Reject the top pick if the signal bar rose too far from its open.
        "max_signal_rise_pct": None,
        # [[trigger %, keep %], ...]: once a bar closes trigger% in profit, the stop moves to keep% in profit
        # (above the ~0.16% round-trip costs on ₹40k, so a locked trade still nets a win). [] = no lock.
        # v4 was [[0.4, 0.2], [0.8, 0.4]].
        "lock_steps": [[0.8, 0.4]],
    }

    def on_bar(self, bar, state):
        if bar.bar_index != self.params["entry_bar"]:
            return None
        p = self.params
        cap = p["max_signal_rise_pct"]
        if cap is not None and (is_missing(getattr(bar, "open", None)) or
                                bar.close / bar.open - 1 > cap / 100 + 1e-12):
            return None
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
    Backtest on Kite 5m, Feb 2025-17 Nov 2026, drift_short's .env risk (₹40k, ₹400 risk, 2R, 13:30 exit, top
    candidate only, the 0.8% profit lock), after costs: on the days drift_short made no trade, 118 trades, win
    60%, +₹4.6k (2025 +₹4.3k, 2026 +₹0.3k; since July 2026 -₹1.9k); with drift_short, +₹13.7k (alone +₹9.1k),
    max drawdown ₹4.9k (₹3.4k). With v4's two-step lock it made +₹2.6k. In the earlier research (v4's lock,
    5 candidates) every 10:15 variant tried (VWAP cap 0 / 0.25%, NIFTY below its open / the previous close /
    its open - 0.2%) added +₹2.2-3.8k; the same entry on any market day, or at 11:15, did not pay.

    v3 (2026-11-19) changes no code here, only the screener: trade only on days NIFTY opened flat or up
    (TRADING_IN_PLAY_MIN_MARKET_GAP_PCT=0). On the days drift_short v6 leaves idle, gap-down days lost -₹1.9k. Same
    backtest to 19 Nov 2026, ₹600 risk: 111 trades instead of 155, win 62.2% (58.1%), +₹6.0k (+₹4.1k), 2026
    +₹1.1k (-₹1.3k), since July -₹1.0k (-₹3.3k), drawdown ₹2.6k (₹5.3k). The filter helped at 6 of 7 entry
    times from 10:05 to 10:35. The entry time itself stays at 10:15: results jump from bar to bar (10:20 -₹1.0k,
    10:30 +₹10.8k), which is noise, not an edge.

    v4 (2026-12-15) changes no code here, only the screener: the 10:10 candle must be red
    (TRADING_IN_PLAY_REQUIRE_RED_BAR), so a drifter that is bouncing into the entry gives its slot to the next one.
    Backtest Feb 2025-14 Dec 2026, live settings: win 80.0% vs 67.6%, +₹237.0k vs +₹196.2k, drawdown ₹9.5k vs
    ₹26.1k (numbers in docker-compose.yml).
    """

    key = "drift_late"
    version = "4"
    # drift_short as it trades live (.env TRADING_STRATEGY_PARAMS), entered at 10:15 and only at or below VWAP.
    defaults = {**DriftShort.defaults, "entry_bar": 11, "stop": "structure", "target_r": 2.0,
                "max_vwap_ext_pct": 0.0}
