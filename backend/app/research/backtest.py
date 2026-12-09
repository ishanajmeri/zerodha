"""Event-driven intraday backtester for one strategy over a set of symbols.

Execution assumptions (conservative on purpose):
- A signal produced on bar t's close is filled at bar t+1's open, with slippage. A limit signal fills
  (without slippage) only if bar t+1 trades through its limit, at the limit or the better open.
- A market entry cannot fill into a price lock: a short when the signal bar is flat at the session low (the
  stock sits on its lower price band and nobody is buying), or a long when it is flat at the session high.
  It fills at bar t+1's close if that bar closed off its own extreme (two-way trade resumed), else not at all.
  The paper trader does the same on ticks: it waits for the first tick back off the extreme, until the
  signal expires.
- Quantity comes from the risk budget and the distance between the actual fill and
  the stop, then is capped by available capital (capital x leverage).
- If one bar touches both stop and target, the stop is assumed to have hit first.
- A stop that gaps fills at the (worse) open; targets fill at the target price.
- Positions are closed at the open of the first bar at/after FORCE_EXIT_BY, or, when the session has no
  such bar, at the close of the position's last bar of the session.
- Strategy.manage runs on each bar close of an open position; a tighter stop applies from
  the next bar, and EXIT closes at the next bar's open.
- With an InPlayFilter, only the day's selected symbols trade, and only from the selection bar on.
- Portfolio limits (trades/day, open positions, daily loss) apply across symbols.
  The daily-loss stop uses realized net P&L.
"""

import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

import numpy as np
import pandas as pd

from app.research.costs import CostModel
from app.research.indicators import add_features
from app.research.universe import InPlayFilter, restrict_to_selection, select_in_play
from app.strategies.base import EXIT, PositionView, Signal, Strategy
from app.trading.risk import RiskConfig, entry_block_reason, position_size

BAR_COLUMNS = ["symbol", "ts", "session_date", "open", "high", "low", "close", "volume"]


@dataclass
class Trade:
    symbol: str
    side: str
    session_date: date
    qty: int
    entry_time: datetime
    entry_price: float
    stop: float
    target: float | None
    initial_risk: float
    exit_time: datetime | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    gross_pnl: float = 0.0
    fees: float = 0.0
    slippage: float = 0.0
    net_pnl: float = 0.0
    signal: dict[str, Any] = field(default_factory=dict)
    bars_held: int = 0
    exit_next: bool = False

    @property
    def r_multiple(self) -> float:
        return self.net_pnl / self.initial_risk if self.initial_risk else 0.0


@dataclass
class BacktestResult:
    strategy: dict[str, Any]
    trades: list[Trade]
    sessions: list[date]
    skipped: Counter
    metrics: dict[str, Any]


def prepare_bars(bars: pd.DataFrame, strategy: Strategy) -> pd.DataFrame:
    missing = set(BAR_COLUMNS) - set(bars.columns)
    if missing:
        raise ValueError(f"bars missing columns {sorted(missing)}")
    frames = [
        add_features(g.sort_values("ts").reset_index(drop=True), **strategy.feature_params())
        for _, g in bars.groupby("symbol", sort=True)
    ]
    return pd.concat(frames, ignore_index=True).sort_values(["ts", "symbol"], kind="stable").reset_index(drop=True)


def run_backtest(
    bars: pd.DataFrame,
    strategy: Strategy,
    risk: RiskConfig | None = None,
    costs: CostModel | None = None,
    sessions: Iterable[date] | None = None,
    prepared: pd.DataFrame | None = None,
    in_play: InPlayFilter | None = None,
) -> BacktestResult:
    """`sessions` restricts trading to those dates; features still use all bars (warm-up)."""
    risk = risk or RiskConfig.from_settings()
    costs = costs or CostModel()
    frame = prepared if prepared is not None else prepare_bars(bars, strategy)
    if sessions is not None:
        frame = frame[frame["session_date"].isin(set(sessions))]
    session_list = sorted(frame["session_date"].unique())
    if in_play is not None:
        frame = restrict_to_selection(frame, select_in_play(frame, in_play))
    engine = _Engine(strategy, risk, costs, in_play.select_bar if in_play else 0)
    for ts, group in frame.groupby("ts", sort=True):
        engine.step(ts, list(group.itertuples(index=False)))
    engine.finish()
    described = strategy.describe()
    if in_play is not None:
        described = {**described, "in_play": in_play.describe()}
    return BacktestResult(
        strategy=described,
        trades=engine.closed,
        sessions=session_list,
        skipped=engine.skipped,
        metrics=compute_metrics(engine.closed, session_list, risk, engine.skipped),
    )


class _Engine:
    def __init__(self, strategy: Strategy, risk: RiskConfig, costs: CostModel, first_signal_bar: int = 0):
        self.strategy, self.risk, self.costs = strategy, risk, costs
        # With in-play selection, bars before the selection bar would be trading on information from the future.
        self.first_signal_bar = max(first_signal_bar - 1, 0)
        self.open: dict[str, Trade] = {}
        self.closed: list[Trade] = []
        self.pending: dict[str, tuple[date, Signal]] = {}
        self.session_state: dict[tuple[str, date], dict] = {}
        self.day_trades: Counter = Counter()
        self.day_net: Counter = Counter()
        self.last_bar: dict[str, Any] = {}
        self.session_range: dict[tuple[str, date], tuple[float, float]] = {}  # (low, high) through the last bar
        self.skipped: Counter = Counter()
        self.day: date | None = None

    def step(self, ts: datetime, rows: list) -> None:
        day = rows[0].session_date
        if self.day is not None and day != self.day:
            # Intraday only: anything still open when a new session starts is closed at its last bar's close.
            # Happens when a session has no bar at/after FORCE_EXIT_BY (Kite candles end at 15:15 since Aug 2026),
            # and must happen before this session's entries: a stale position would block them.
            for t in [t for t in self.open.values() if t.session_date < day]:
                bar = self.last_bar[t.symbol]
                side = "sell" if t.side == "long" else "buy"
                self._close(t, bar.ts, self.costs.slipped(side, bar.close), "session_end", side, bar.close)
        self.day = day
        for bar in rows:
            pos = self.open.get(bar.symbol)
            if pos and pos.session_date != bar.session_date:
                prev = self.last_bar[bar.symbol]
                self._close(pos, prev.ts, prev.close, "session_gap", "sell" if pos.side == "long" else "buy")

        fills = [(bar, self.pending.pop(bar.symbol)) for bar in rows if bar.symbol in self.pending]
        late: list[tuple[Any, Signal]] = []
        for bar, (sig_session, sig) in sorted(fills, key=lambda f: -f[1][1].score):
            if sig_session != bar.session_date:
                self.skipped["signal_expired_overnight"] += 1
                continue
            if sig.limit_price is None and self._price_locked(bar, sig.side):
                late.append((bar, sig))
                continue
            self._try_enter(bar, sig)

        for bar in rows:
            if bar.symbol in self.open:
                self._manage(self.open[bar.symbol], bar)

        # Entries held back by a price lock fill at this bar's close, after the bar has been managed: the
        # position did not exist while the bar traded.
        for bar, sig in late:
            freed = bar.close > bar.low if sig.side == "short" else bar.close < bar.high
            if freed:
                self.skipped["entry_delayed_price_lock"] += 1
                self._try_enter(bar, sig, reference=bar.close)
            else:
                self._skip("entry_price_locked")

        for bar in rows:
            self.last_bar[bar.symbol] = bar
            lo, hi = self.session_range.get((bar.symbol, bar.session_date), (bar.low, bar.high))
            self.session_range[(bar.symbol, bar.session_date)] = (min(lo, bar.low), max(hi, bar.high))
            state = self.session_state.setdefault((bar.symbol, bar.session_date), {})
            pos = self.open.get(bar.symbol)
            if pos is not None:
                self._apply_manage(pos, bar, state)
            sig = self.strategy.on_bar(bar, state)
            if sig is None or bar.bar_index < self.first_signal_bar:
                continue
            if bar.symbol in self.open:
                self.skipped["already_in_position"] += 1
            elif sig.side == "short" and not self.risk.allow_shorts:
                self.skipped["shorts_disabled"] += 1
            else:
                self.pending[bar.symbol] = (bar.session_date, sig)

    def _price_locked(self, bar, side: str) -> bool:
        """True when the signal bar (the one before `bar`) was flat at the session extreme a `side` entry sells or
        buys into: the stock is pinned on its price band and that side cannot trade."""
        prev = self.last_bar.get(bar.symbol)
        if prev is None or prev.session_date != bar.session_date or prev.high != prev.low:
            return False
        lo, hi = self.session_range[(bar.symbol, bar.session_date)]
        if lo == hi:  # one price all session: yesterday's close tells an upper lock from a lower one
            ref = getattr(prev, "prev_close", None)
            if ref is None or ref != ref:
                return False
            return prev.close < ref if side == "short" else prev.close > ref
        return prev.close <= lo if side == "short" else prev.close >= hi

    def _try_enter(self, bar, sig: Signal, reference: float | None = None) -> None:
        r, day = self.risk, bar.session_date
        blocked = entry_block_reason(r, bar.ts.time(), self.day_trades[day], self.day_net[day], len(self.open))
        if blocked:
            return self._skip(blocked)
        long = sig.side == "long"
        if sig.limit_price is not None:
            lim = sig.limit_price
            if (bar.low > lim) if long else (bar.high < lim):
                return self._skip("limit_not_filled")
            price = min(lim, bar.open) if long else max(lim, bar.open)
        else:
            reference = bar.open if reference is None else reference
            price = self.costs.slipped("buy" if long else "sell", reference)
        in_use = sum(t.entry_price * t.qty for t in self.open.values())
        qty, risk_ps = position_size(r, sig.side, price, sig.stop, in_use)
        if not qty:
            return self._skip(risk_ps)

        target = None
        if sig.target_r:
            target = price + sig.target_r * risk_ps if long else price - sig.target_r * risk_ps
        trade = Trade(
            symbol=bar.symbol, side=sig.side, session_date=day, qty=qty, entry_time=bar.ts,
            entry_price=price, stop=sig.stop, target=target, initial_risk=risk_ps * qty,
            fees=self.costs.order_charges("buy" if long else "sell", price, qty),
            slippage=0.0 if sig.limit_price is not None else abs(price - reference) * qty,
            signal={"score": sig.score, **sig.reason},
        )
        self.open[bar.symbol] = trade
        self.day_trades[day] += 1

    def _apply_manage(self, t: Trade, bar, state: dict) -> None:
        t.bars_held += 1
        view = PositionView(t.side, t.entry_price, t.stop, t.initial_risk / t.qty, t.bars_held)
        action = self.strategy.manage(bar, view, state)
        if action == EXIT:
            t.exit_next = True
        elif action is not None:
            t.stop = max(t.stop, action) if t.side == "long" else min(t.stop, action)

    def _manage(self, t: Trade, bar) -> None:
        long = t.side == "long"
        exit_side = "sell" if long else "buy"
        if bar.ts.time() >= self.risk.force_exit_by:
            return self._close(t, bar.ts, self.costs.slipped(exit_side, bar.open), "time_exit", exit_side, bar.open)
        if t.exit_next:
            return self._close(t, bar.ts, self.costs.slipped(exit_side, bar.open), "strategy_exit", exit_side, bar.open)
        stop_hit = bar.low <= t.stop if long else bar.high >= t.stop
        if stop_hit:
            ref = min(bar.open, t.stop) if long else max(bar.open, t.stop)
            return self._close(t, bar.ts, self.costs.slipped(exit_side, ref), "stop", exit_side, ref)
        if t.target is not None and (bar.high >= t.target if long else bar.low <= t.target):
            return self._close(t, bar.ts, t.target, "target", exit_side)

    def _close(self, t: Trade, ts, price: float, reason: str, side: str, reference: float | None = None) -> None:
        t.exit_time, t.exit_price, t.exit_reason = ts, price, reason
        t.fees += self.costs.order_charges(side, price, t.qty)
        if reference is not None:
            t.slippage += abs(price - reference) * t.qty
        t.gross_pnl = (price - t.entry_price) * t.qty if t.side == "long" else (t.entry_price - price) * t.qty
        t.net_pnl = t.gross_pnl - t.fees
        self.day_net[t.session_date] += t.net_pnl
        del self.open[t.symbol]
        self.closed.append(t)

    def _skip(self, reason: str) -> None:
        self.skipped[reason] += 1

    def finish(self) -> None:
        for t in list(self.open.values()):
            bar = self.last_bar[t.symbol]
            side = "sell" if t.side == "long" else "buy"
            self._close(t, bar.ts, self.costs.slipped(side, bar.close), "end_of_data", side, bar.close)
        self.pending.clear()


def compute_metrics(trades: list[Trade], sessions: list[date], risk: RiskConfig, skipped: Counter) -> dict:
    n = len(trades)
    net = np.array([t.net_pnl for t in trades], dtype=float)
    wins, losses = net[net > 0], net[net <= 0]
    equity = risk.capital + np.cumsum(net) if n else np.array([risk.capital])
    peak = np.maximum.accumulate(np.concatenate([[risk.capital], equity]))
    drawdown = float((peak - np.concatenate([[risk.capital], equity])).max())

    daily = pd.Series({d: 0.0 for d in sessions}, dtype=float)
    for t in trades:
        daily[t.session_date] += t.net_pnl
    daily_ret = daily / risk.capital
    sharpe = float(daily_ret.mean() / daily_ret.std() * math.sqrt(252)) if len(daily) > 1 and daily_ret.std() > 0 else None

    def side_stats(side):
        s = [t.net_pnl for t in trades if t.side == side]
        return {"trades": len(s), "net_pnl": round(sum(s), 2), "win_rate": round(sum(x > 0 for x in s) / len(s), 3) if s else None}

    return {
        "sessions": len(sessions),
        "trades": n,
        "trades_per_day": round(n / len(sessions), 2) if sessions else 0,
        "win_rate": round(len(wins) / n, 3) if n else None,
        "gross_pnl": round(sum(t.gross_pnl for t in trades), 2),
        "fees": round(sum(t.fees for t in trades), 2),
        "slippage": round(sum(t.slippage for t in trades), 2),
        "net_pnl": round(float(net.sum()), 2),
        "return_pct": round(float(net.sum()) / risk.capital * 100, 2),
        "avg_net_per_trade": round(float(net.mean()), 2) if n else None,
        "avg_r": round(float(np.mean([t.r_multiple for t in trades])), 3) if n else None,
        "profit_factor": round(float(wins.sum() / -losses.sum()), 3) if n and losses.sum() < 0 else None,
        "max_drawdown": round(drawdown, 2),
        "max_drawdown_pct": round(drawdown / risk.capital * 100, 2),
        "daily_sharpe": round(sharpe, 3) if sharpe is not None else None,
        "worst_day": round(float(daily.min()), 2) if len(daily) else None,
        "best_day": round(float(daily.max()), 2) if len(daily) else None,
        "long": side_stats("long"),
        "short": side_stats("short"),
        "exit_reasons": dict(Counter(t.exit_reason for t in trades)),
        "skipped_signals": dict(skipped),
    }
