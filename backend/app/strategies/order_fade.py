from app.strategies.base import Signal, Strategy, is_missing


class OrderFade(Strategy):
    """Short a stock that gapped up on an order win announced overnight, one trade a day.

    A stock qualifies when it published an order-win announcement on NSE between the previous close and today's
    open (app.market.news; the trader hands that list to the screener) and opened min_gap_pct or more above the
    previous close. The screener passes on the one with the largest gap. Signal at the close of the entry bar
    (bar 0, 09:15-09:20), market short on the next tick, stop stop_pct above that close, no target, held to
    FORCE_EXIT_BY (15:15). No list from NSE (blocked, changed, down) means no trade that day.

    EXPERIMENTAL - paper only. Engine backtest on Kite 1-minute candles, 28 Jan 2025-7 Dec 2026, ₹1.25L,
    ₹2,500 risk, 3 bps slippage a side: 173 trades, win 60.1%, +₹115.5k (2025 +₹74.3k, 2026 +₹41.1k), profit
    factor 1.86, drawdown ₹9.9k, all 8 quarters positive. Every entry minute 09:16-09:24 beat both years; from
    09:26 the 2026 profit is about zero and by 09:40 negative, so do not move the entry later. Gap floors 0-3%,
    stops 1-3% and exits 11:00-14:30 all beat both years, none better than these; 15 bps slippage still made
    +₹60.5k. This class on stored 5-minute candles with the live screener (turnover ₹30 crore+): 159 trades, win
    59.7%, +₹95.9k (2025 +₹59.5k, 2026 +₹36.4k), drawdown ₹9.9k. Reasons to doubt it: found after about 100
    cuts of the same data and never tested out of sample; in the 5-minute study the profit was in stocks under ₹100 crore turnover, where a 09:20 fill on a news morning
    is least certain; the top 5 winners are a third of the profit. Judge it on paper results.

    From 2026-12-09 (settings only, trader-fade in docker-compose.yml):
    - Volume floor: the screener needs 2.5x the stock's usual 09:15-09:20 volume (TRADING_IN_PLAY_MIN_RVOL). Same
      5-minute backtest: 114 trades vs 159, losers 41 vs 64, win 64.0%, +₹101.7k (2025 +₹60.1k, 2026 +₹41.6k),
      ₹75k lost on losers vs ₹122k, drawdown ₹6.7k vs ₹9.9k. Floors 1-4 all made +₹95-102k: it removes losing
      trades, it does not add profit. Of 23 entry measures scanned it was the only one beyond chance.
    - Exits: 12:30-14:30 time exits, breakeven locks (0.8-2.5%), giveback locks and 2-8% targets were all tried on
      top; none beat holding to 15:15 in both years.
    - Capital: it trades the drift pot with first call on it; drift_short, entering at the same minute, waits 5
      seconds and stands aside on a day this has entered (see `trader` in docker-compose.yml for the comparison).
    """

    key = "order_fade"
    version = "1"
    uses_indicators = False  # the gap comes with the session context
    needs_order_wins = True
    defaults = {
        "entry_bar": 0,
        "min_gap_pct": 1.0,
        "stop_pct": 2.0,
    }

    def on_bar(self, bar, state):
        p = self.params
        if bar.bar_index != p["entry_bar"]:
            return None
        gap = getattr(bar, "gap_pct", None)
        if is_missing(gap) or gap < p["min_gap_pct"]:
            return None
        return Signal("short", bar.close * (1 + p["stop_pct"] / 100), None, float(gap), {"gap_pct": round(gap, 2)})
