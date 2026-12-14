"""Paper-trading session: turns completed bars into signals and ticks into fills.

Same rules as the backtester (shared RiskConfig, sizing, costs), but driven by a
live tick stream:
- strategies run on completed bars of the trading timeframe;
- an approved signal is entered on the next tick for that symbol (market, with slippage);
- stops are checked on every tick and exit at market; targets exit at the target price;
- a dashboard warning is raised at EXIT_WARNING_AT if anything is still open;
- everything open is closed at FORCE_EXIT_BY;
- new entries are blocked while market data is stale;
- with an InPlayFilter, only the day's selected stocks may signal, from the selection bar on
  (signals on the selection bar wait until every symbol's bar is in and the selection is made);
- Strategy.manage can tighten the stop or exit an open position on each completed bar.
"""

import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

import pandas as pd

from app.market.calendar import IST, SESSION_OPEN
from app.research.costs import CostModel
from app.research.indicators import add_features, next_session_context, session_features
from app.research.universe import InPlayFilter, candidates, market_gap, no_pick_reason, symbol_checks
from app.strategies.base import EXIT, PositionView, Strategy
from app.trading.candles import Bar
from app.trading.execution import OrderManager, OrderRequest
from app.trading.risk import RiskConfig, entry_block_reason, position_size

log = logging.getLogger(__name__)

HISTORY_BARS = 2400  # ~32 sessions of 5m bars: every indicator (incl. 20-session drift) settles, and
# the screen's 25-session history check (min_sessions) can pass
# Select only once every symbol's selection bar has closed: live bars close BarBuilder's grace (2s) after
# the bucket ends, and the flush that closes them runs just before on_clock.
SELECT_DELAY = timedelta(seconds=3)


@dataclass
class Instrument:
    symbol: str
    instrument_id: int
    short_eligible: bool = False
    mis_leverage: float | None = None  # Zerodha's MIS leverage for the stock (None = unknown: sized at 1x)


@dataclass
class OpenPosition:
    position_id: uuid.UUID | None
    signal_id: uuid.UUID | None
    symbol: str
    instrument_id: int
    side: str
    qty: int
    entry_price: float
    entry_time: datetime
    stop: float
    target: float | None
    initial_risk: float
    entry_fees: float
    slippage: float
    session_date: date
    bars_held: int = 0

    def unrealized(self, price: float) -> float:
        return (price - self.entry_price) * self.qty if self.side == "long" else (self.entry_price - price) * self.qty


@dataclass(frozen=True)
class Account:
    """Compounding: the whole account's starting capital, the strategies whose closed trades are its P&L, and the
    first session counted. Each day's entries are sized on capital and risk times equity / base."""
    capital: float  # equity on `since`
    strategies: tuple[str, ...]
    since: date
    sized_for: float = 0  # account size the traders' capital / risk settings are written for; 0 = capital

    @property
    def base(self) -> float:
        return self.sized_for or self.capital


@dataclass
class PendingEntry:
    signal_id: uuid.UUID
    symbol: str
    side: str
    stop: float
    target_r: float | None
    session_date: date
    expires_at: datetime
    reason: dict = field(default_factory=dict)
    limit: float | None = None
    capital_pools: int = 1  # idle lenders whose capital this entry is sized on (pool_idle_capital)
    not_before: datetime | None = None  # no fill before this (entry_delay_seconds)
    # Set when the signal bar was flat at the session extreme this entry trades into (short at the low, long at
    # the high): the stock is pinned on its price band and a market order would not fill. Holds the worst price
    # seen since; the entry fills on the first tick back off it.
    locked_extreme: float | None = None

    def limit_reached(self, price: float) -> bool:
        return self.limit is None or (price <= self.limit if self.side == "long" else price >= self.limit)

    def price_locked(self, price: float) -> bool:
        """True while `price` is still at or beyond the locked extreme (and moves the extreme with it)."""
        if self.locked_extreme is None:
            return False
        if price > self.locked_extreme if self.side == "short" else price < self.locked_extreme:
            return False
        self.locked_extreme = price
        return True


class PaperSession:
    def __init__(
        self,
        strategy: Strategy,
        instruments: dict[str, Instrument],
        risk: RiskConfig,
        orders: OrderManager,
        store,
        timeframe: str = "5m",
        costs: CostModel | None = None,
        history: pd.DataFrame | None = None,
        allow_shorts: bool = False,
        in_play: InPlayFilter | None = None,
        share_capital_with: tuple[str, ...] = (),
        pool_idle_capital: bool = False,
        account: Account | None = None,
        entry_delay_seconds: float = 0,
    ):
        self.strategy = strategy
        self.instruments = instruments
        self.risk = risk
        self.orders = orders
        self.store = store
        self.timeframe = timeframe
        self.minutes = int(timeframe.rstrip("m"))
        self.costs = costs or CostModel()
        self.allow_shorts = allow_shorts
        if strategy.needs_order_wins:
            if in_play is None:
                raise ValueError(f"{strategy.key} needs the screener on (TRADING_IN_PLAY_TOP > 0)")
            if in_play.news_symbols is None:
                in_play = replace(in_play, news_symbols=())  # nothing may be picked until the day's list arrives
        self.in_play = in_play
        # Strategy keys of the traders whose capital this one borrows: it takes no new entry on a day when every
        # one of them has already opened a position. "a|b" is one lender whose capital either trader may use.
        self.share_capital_with = share_capital_with
        # True: an entry is sized on every idle lender's capital (capital and risk per trade times the number of
        # idle lenders), instead of on one lender's.
        self.pool_idle_capital = pool_idle_capital
        self.account = account  # None = fixed capital
        # An approved entry may not fill until this long after its signal bar closed: time for a trader with first
        # call on the shared capital, entering at the same moment, to put its own entry on record.
        self.entry_delay = timedelta(seconds=entry_delay_seconds)
        self._equity_scale: dict[date, float] = {}
        # Set while missed bars are being back-filled after a mid-session start.
        self.hold_selection = False
        self.latest_features: dict[str, pd.DataFrame] = {}  # last bar's features per symbol
        self.selection: dict[date, set[str]] = {}
        self.awaiting_selection: list[tuple] = []
        self.history: dict[str, list[dict]] = {s: [] for s in instruments}
        if history is not None and not history.empty:
            for sym, g in history.sort_values("ts").groupby("symbol"):
                if sym in self.history:
                    cols = ["ts", "session_date", "open", "high", "low", "close", "volume"]
                    self.history[sym] = g[cols].to_dict("records")[-HISTORY_BARS:]
        self.session_state: dict[tuple[str, date], dict] = {}
        self.day_context: dict[tuple[str, date], dict] = {}  # next_session_context, for strategies without indicators
        self.open: dict[str, OpenPosition] = {}
        self.pending: dict[str, PendingEntry] = {}
        self.exit_limits: dict[uuid.UUID, float] = {}  # resting limit exits the user placed from the dashboard
        self.day_trades: Counter = Counter()
        self.day_net: Counter = Counter()
        self.last_price: dict[str, float] = {}
        self.last_tick_at: dict[str, datetime] = {}
        self.data_ok = True
        self._loss_limit_logged: set[date] = set()
        self._exit_warned: set[date] = set()

    # --- recovery -----------------------------------------------------------
    def restore(self, state: dict, today: date) -> None:
        for row in state["positions"]:
            sym = row["symbol"]
            if sym not in self.instruments:
                log.warning("Recovered position in %s is outside the configured universe; still managing it", sym)
                self.instruments[sym] = Instrument(sym, row["instrument_id"])
                self.history.setdefault(sym, [])
            meta = row["metadata"] or {}
            self.open[sym] = OpenPosition(
                position_id=row["id"], signal_id=row["signal_id"], symbol=sym, instrument_id=row["instrument_id"],
                side=row["side"], qty=row["quantity"], entry_price=float(row["average_entry_price"]),
                entry_time=row["opened_at"], stop=float(row["stop_price"]),
                target=float(row["target_price"]) if row["target_price"] is not None else None,
                initial_risk=float(row["initial_risk"] or 0), entry_fees=float(meta.get("entry_fees", 0)),
                slippage=float(meta.get("entry_slippage", 0)), session_date=row["session_date"],
            )
            self.store.adopt_position(row["id"])
        self.day_trades[today] = state["closed_trades"] + sum(1 for p in self.open.values() if p.session_date == today)
        self.day_net[today] = state["net"]

    def set_news_symbols(self, symbols) -> None:
        """The only stocks the screener may pick from now on (order_fade: overnight order wins)."""
        self.in_play = replace(self.in_play, news_symbols=tuple(sorted(symbols)))

    def prime_session(self, day: date) -> None:
        """Before the open, work out each symbol's session context (drift, turnover, ...) so the first bars
        don't have to. After a mid-day restart, also replay today's completed bars through the strategy so
        its per-session state (e.g. 'already traded the breakout') is rebuilt. Signals are discarded."""
        for sym, rows in self.history.items():
            if not self.strategy.uses_indicators:
                self._context(sym, day)
            if not rows or rows[-1]["session_date"] != day:
                continue
            state = self.session_state.setdefault((sym, day), {})
            for row in self._session_features(sym, day).itertuples(index=False):
                self.strategy.on_bar(row, state)

    def _context(self, sym: str, day: date) -> dict:
        key = (sym, day)
        if key not in self.day_context:
            prior = [r for r in self.history[sym] if r["session_date"] < day]
            self.day_context[key] = next_session_context(pd.DataFrame(prior))
        return self.day_context[key]

    def _session_features(self, sym: str, day: date) -> pd.DataFrame:
        """Featured bars of `day` for one symbol, from its history."""
        rows = self.history[sym]
        if self.strategy.uses_indicators:
            frame = add_features(pd.DataFrame(rows).assign(symbol=sym), **self.strategy.feature_params())
            return frame[frame["session_date"] == day]
        start = len(rows)
        while start and rows[start - 1]["session_date"] == day:
            start -= 1
        return session_features(pd.DataFrame(rows[start:]).assign(symbol=sym), self._context(sym, day))

    # --- market data ----------------------------------------------------------
    def on_tick(self, symbol: str, price: float, ts: datetime) -> None:
        if symbol not in self.instruments or price <= 0:
            return
        self.last_price[symbol] = price
        self.last_tick_at[symbol] = ts
        pos = self.open.get(symbol)
        if pos is not None and pos.session_date != ts.date():
            self._exit(pos, price, ts, "stale_session", "market")
            pos = None
        pending = self.pending.get(symbol)
        if pending is not None and not pending.price_locked(price) and pending.limit_reached(price) and \
                (pending.not_before is None or ts >= pending.not_before):
            self._try_fill(self.pending.pop(symbol), price, ts)
            pos = self.open.get(symbol)
        if pos is not None and self._limit_exit(pos, price, ts):
            return
        if pos is not None:
            self._manage(pos, price, ts)

    def on_bar(self, bar: Bar, actionable: bool = True) -> None:
        """`actionable=False` adds a back-filled bar to history and strategy state without acting
        on its signal: by the time it is fetched, its entry moment has passed."""
        if bar.symbol not in self.instruments:
            return
        session_date = bar.ts.date()
        rows = self.history[bar.symbol]
        rows.append({"ts": bar.ts, "session_date": session_date, "open": bar.open, "high": bar.high,
                     "low": bar.low, "close": bar.close, "volume": bar.volume})
        del rows[:-HISTORY_BARS]
        if self.in_play is not None and session_date in self.selection and \
                bar.symbol not in self.selection[session_date] and bar.symbol not in self.open:
            return  # not in play today: keep its history for the next screen, skip the indicator work
        last = self._session_features(bar.symbol, session_date).tail(1)
        self.latest_features[bar.symbol] = last
        row = next(last.itertuples(index=False))
        state = self.session_state.setdefault((bar.symbol, session_date), {})
        pos = self.open.get(bar.symbol)
        if pos is not None:
            self._strategy_manage(pos, row, state, bar.ts + timedelta(minutes=self.minutes))
        sig = self.strategy.on_bar(row, state)
        if sig is None or not actionable:
            return
        if self.in_play is not None:
            if row.bar_index < self.in_play.select_bar - 1:
                return  # before the selection is known
            if session_date not in self.selection:
                self.awaiting_selection.append((bar, sig))
                return
            if bar.symbol not in self.selection[session_date]:
                return
        self._consider(bar, sig)

    def _consider(self, bar: Bar, sig) -> None:
        session_date = bar.ts.date()
        bar_end = bar.ts + timedelta(minutes=self.minutes)
        inst = self.instruments[bar.symbol]
        reject = None
        pools = 1
        if bar.symbol in self.open:
            reject = "already_in_position"
        elif bar.symbol in self.pending:
            reject = "entry_already_pending"
        elif self.in_play is not None and bar.symbol == self.in_play.market_symbol:
            return
        elif sig.side == "short" and not (self.allow_shorts and inst.short_eligible):
            reject = "short_not_permitted"
        elif not self.data_ok:
            reject = "stale_market_data"
        else:
            reject = entry_block_reason(self.risk, bar_end.time(), self.day_trades[session_date],
                                        self.day_net[session_date], len(self.open))
            if reject is None and self.share_capital_with:
                idle = self._idle_lenders(session_date)
                if not idle:
                    reject = "capital_in_use"
                elif self.pool_idle_capital:
                    pools = idle
        signal_id = self.store.insert_signal(
            inst.instrument_id, self.strategy.describe(), session_date, sig.side, self.timeframe, bar.close,
            sig.stop, sig.score,
            {**sig.reason, "target_r": sig.target_r, **({"capital_pools": pools} if pools > 1 else {})}, bar_end,
            "rejected" if reject else "approved", reject,
        )
        if reject:
            self._note_block(session_date, reject, bar.symbol, bar_end)
            return
        self.pending[bar.symbol] = PendingEntry(signal_id, bar.symbol, sig.side, sig.stop, sig.target_r,
                                                session_date, bar_end + timedelta(minutes=self.minutes), sig.reason,
                                                sig.limit_price, pools,
                                                bar_end + self.entry_delay if self.entry_delay else None,
                                                self._locked_extreme(bar, sig))

    def _locked_extreme(self, bar: Bar, sig) -> float | None:
        """The bar's price when it is flat at the session extreme a market entry on `sig.side` trades into."""
        if sig.limit_price is not None or bar.high != bar.low:
            return None
        rows = self.history[bar.symbol]
        day = [r for r in rows if r["session_date"] == bar.ts.date()]
        lo, hi = min((r["low"] for r in day), default=bar.low), max((r["high"] for r in day), default=bar.high)
        if lo == hi:  # one price all session: yesterday's close tells an upper lock from a lower one
            before = [r for r in rows if r["session_date"] < bar.ts.date()]
            if not before:
                return None
            lo = hi = before[-1]["close"]
            locked = bar.close < lo if sig.side == "short" else bar.close > hi
        else:
            locked = bar.close <= lo if sig.side == "short" else bar.close >= hi
        return bar.close if locked else None

    def _idle_lenders(self, session_date: date) -> int:
        """How many of the lenders (share_capital_with; "a|b" is one) have their capital free today."""
        lenders = [set(k.split("|")) for k in self.share_capital_with]
        in_use = self.store.strategies_with_positions(session_date, [k for g in lenders for k in g])
        return sum(1 for g in lenders if not in_use & g)

    def on_clock(self, now: datetime) -> None:
        if self.in_play is not None:
            self._maybe_select(now)
        for sym, p in list(self.pending.items()):
            if now >= p.expires_at or now.date() != p.session_date:
                del self.pending[sym]
                reason = "limit_not_filled" if p.limit is not None else \
                    "price_locked" if p.locked_extreme is not None else "no_tick_before_expiry"
                self.store.set_signal_status(p.signal_id, "expired", reason)
        if self.open and self.risk.exit_warning_at <= now.time() < self.risk.force_exit_by:
            self._warn_open_positions(now)
        if now.time() >= self.risk.force_exit_by:
            for pos in list(self.open.values()):
                price = self.last_price.get(pos.symbol)
                if price is not None:
                    self._exit(pos, price, now, "time_exit", "market")

    def manual_exits(self, now: datetime) -> int:
        """Act on the user's exit requests from the dashboard. At market: close at the last traded price.
        With a limit: a marketable limit (long: last >= limit, short: last <= limit) fills at once at the last
        price; otherwise it rests, and the first tick that reaches it fills it at the limit (see on_tick).
        A position with no price yet (e.g. just after a restart) waits for its first tick."""
        if not self.open:
            self.exit_limits.clear()
            return 0
        wanted = self.store.exit_requests([p.position_id for p in self.open.values()])
        resting = {i: v for i, v in wanted.items() if v is not None}
        closed = 0
        for pos in list(self.open.values()):
            price = self.last_price.get(pos.symbol)
            if pos.position_id not in wanted or price is None:
                continue
            limit = wanted[pos.position_id]
            if limit is None:
                self._exit(pos, price, now, "manual_exit", "market")
                closed += 1
            elif self._limit_reached(pos, limit, price):
                # newly placed and already marketable: fills now at the market; a resting one that the last
                # price has reached (a tick we didn't see) fills at its limit
                new = self.exit_limits.get(pos.position_id) != limit  # placed or changed since the last check
                self._exit(pos, price if new else limit, now, "manual_exit", "market" if new else "limit",
                           limit_price=None if new else limit)
                closed += 1
        self.exit_limits = {i: v for i, v in resting.items() if any(p.position_id == i for p in self.open.values())}
        return closed

    @staticmethod
    def _limit_reached(pos: OpenPosition, limit: float, price: float) -> bool:
        return price >= limit if pos.side == "long" else price <= limit

    def _limit_exit(self, pos: OpenPosition, price: float, ts: datetime) -> bool:
        """Fill a resting limit exit at its limit when this tick reaches it."""
        limit = self.exit_limits.get(pos.position_id)
        if limit is None or not self._limit_reached(pos, limit, price):
            return False
        del self.exit_limits[pos.position_id]
        self._exit(pos, limit, ts, "manual_exit", "limit", limit_price=limit)
        return True

    def _warn_open_positions(self, now: datetime) -> None:
        day = now.date()
        if day in self._exit_warned:
            return
        self._exit_warned.add(day)
        symbols = sorted(self.open)
        unrealized = {s: round(self.open[s].unrealized(self.last_price[s]), 2) for s in symbols if s in self.last_price}
        cutoff = self.risk.force_exit_by.strftime("%H:%M")
        self.store.risk_event(day, "warning", "open_before_force_exit",
                              f"{len(symbols)} position(s) still open, force exit at {cutoff}: {', '.join(symbols)}",
                              {"symbols": symbols, "unrealized": unrealized, "force_exit_by": cutoff}, now)

    def _maybe_select(self, now: datetime) -> None:
        day = now.date()
        open_ = datetime.combine(day, SESSION_OPEN, IST)
        if self.hold_selection or day in self.selection or \
                now < open_ + timedelta(minutes=self.minutes * self.in_play.select_bar) + SELECT_DELAY:
            return
        rows = []
        for sym, hist in self.history.items():
            if not hist or hist[-1]["session_date"] != day:
                continue
            # on_bar just computed the selection bar's features; with hundreds of stocks, don't redo them.
            cached = self.latest_features.get(sym)
            if cached is not None and cached["session_date"].iloc[0] == day and \
                    cached["bar_index"].iloc[0] == self.in_play.select_bar - 1:
                rows.append(cached)
                continue
            today = self._session_features(sym, day)
            rows.append(today[today["bar_index"] == self.in_play.select_bar - 1])
        picked: list[str] = []
        why, gap = "no stock had a bar at the selection time", None
        watched: dict[str, dict] = {}
        if rows:
            cand = pd.concat(rows, ignore_index=True)
            cand["score"] = candidates(cand, self.in_play)
            picked = list(cand.dropna(subset=["score"]).nlargest(self.in_play.top_n, "score")["symbol"])
            why = None if picked else no_pick_reason(cand, self.in_play)
            gap = market_gap(cand, self.in_play).iloc[0]
            if self.in_play.news_symbols:
                watched = symbol_checks(cand, self.in_play, self.in_play.news_symbols)
        self.selection[day] = set(picked)
        if picked:
            log.info("%s in play today: %s", self.strategy.key, ", ".join(picked))
        else:
            log.info("%s no pick today: %s", self.strategy.key, why)
        self.store.risk_event(day, "info", "in_play_selection",
                              f"Stocks in play today: {', '.join(picked) or f'none qualified ({why})'}",
                              {"symbols": picked, "reason": why,
                               "market_gap_pct": None if pd.isna(gap) else round(float(gap), 2),
                               "symbol_checks": watched,
                               "filter": self.in_play.describe()}, now)
        waiting, self.awaiting_selection = self.awaiting_selection, []
        for bar, sig in waiting:
            if bar.ts.date() == day and bar.symbol in self.selection[day]:
                self._consider(bar, sig)

    def _strategy_manage(self, pos: OpenPosition, row, state: dict, now: datetime) -> None:
        pos.bars_held += 1
        risk_ps = pos.initial_risk / pos.qty if pos.qty else 0.0
        action = self.strategy.manage(row, PositionView(pos.side, pos.entry_price, pos.stop, risk_ps, pos.bars_held),
                                      state)
        if action == EXIT:
            price = self.last_price.get(pos.symbol, row.close)
            self._exit(pos, price, now, "strategy_exit", "market")
        elif action is not None:
            tighter = max(pos.stop, action) if pos.side == "long" else min(pos.stop, action)
            if tighter != pos.stop:
                pos.stop = tighter
                if pos.position_id is not None:
                    self.store.update_stop(pos.position_id, tighter)

    def set_data_ok(self, ok: bool, now: datetime, detail: dict) -> None:
        if ok != self.data_ok:
            self.store.risk_event(now.date(), "info" if ok else "critical", "market_data",
                                  "Market data recovered" if ok else "Market data stale; new entries blocked",
                                  detail, now)
        self.data_ok = ok

    # --- decisions ------------------------------------------------------------
    def _try_fill(self, p: PendingEntry, price: float, ts: datetime) -> None:
        reject = entry_block_reason(self.risk, ts.time(), self.day_trades[p.session_date],
                                    self.day_net[p.session_date], len(self.open))
        if reject is None and not self.data_ok:
            reject = "stale_market_data"
        # Checked again at the fill: a lender may have entered since the signal was approved.
        if reject is None and self.share_capital_with and self._idle_lenders(p.session_date) < p.capital_pools:
            reject = "capital_in_use"
        long = p.side == "long"
        # A limit entry fills at the limit, or at the tick if that is already better (opened through it).
        limit_fill = None if p.limit is None else (min(p.limit, price) if long else max(p.limit, price))
        expected = limit_fill if limit_fill is not None else self.costs.slipped("buy" if long else "sell", price)
        if reject is None:
            in_use = sum(o.entry_price * o.qty for o in self.open.values())
            mult = p.capital_pools * self.equity_scale(p.session_date)
            risk = self.risk if mult == 1 else replace(
                self.risk, capital=self.risk.capital * mult, risk_per_trade=self.risk.risk_per_trade * mult)
            qty, risk_ps = position_size(risk, p.side, expected, p.stop, in_use,
                                         self.instruments[p.symbol].mis_leverage or 1.0)
            if not qty:
                reject = risk_ps
        if reject:
            self.store.set_signal_status(p.signal_id, "rejected", reject)
            self._note_block(p.session_date, reject, p.symbol, ts)
            return

        inst = self.instruments[p.symbol]
        fill = self.orders.submit(OrderRequest(
            symbol=p.symbol, instrument_id=inst.instrument_id, side="buy" if long else "sell", position_side=p.side,
            qty=qty, order_type="market" if limit_fill is None else "limit", reference_price=price,
            limit_price=limit_fill, idempotency_key=f"{p.signal_id}:entry", purpose="entry", signal_id=p.signal_id,
        ), ts)
        risk_ps = fill.price - p.stop if long else p.stop - fill.price
        target = None
        if p.target_r and risk_ps > 0:
            target = fill.price + p.target_r * risk_ps if long else fill.price - p.target_r * risk_ps
        pos = OpenPosition(None, p.signal_id, p.symbol, inst.instrument_id, p.side, fill.qty, fill.price, ts, p.stop,
                           target, max(risk_ps, 0) * fill.qty, fill.fees, fill.slippage, p.session_date)
        pos.position_id = self.store.open_position(pos)
        self.store.set_signal_status(p.signal_id, "executed")
        self.open[p.symbol] = pos
        self.day_trades[p.session_date] += 1
        self._manage(pos, price, ts)  # the entry tick may already be through the stop

    def equity_scale(self, day: date) -> float:
        """Account equity at the start of `day` / its starting capital (1.0 without compounding). Fixed for the day,
        so every trader in the account sizes the day's entries on the same equity."""
        if self.account is None:
            return 1.0
        if day not in self._equity_scale:
            net = self.store.account_net(self.account.strategies, self.account.since, day)
            equity = max(self.account.capital + net, 0.0)
            self._equity_scale[day] = equity / self.account.base
            log.info("Account equity for %s: ₹%.0f (₹%.0f + ₹%.0f since %s), sizes x%.4f", day, equity,
                     self.account.capital, net, self.account.since, self._equity_scale[day])
        return self._equity_scale[day]

    def _manage(self, pos: OpenPosition, price: float, ts: datetime) -> None:
        if pos.symbol not in self.open:
            return
        long = pos.side == "long"
        if ts.time() >= self.risk.force_exit_by:
            return self._exit(pos, price, ts, "time_exit", "market")
        if (price <= pos.stop) if long else (price >= pos.stop):
            return self._exit(pos, price, ts, "stop", "market")
        if pos.target is not None and ((price >= pos.target) if long else (price <= pos.target)):
            return self._exit(pos, price, ts, "target", "limit")

    def _exit(self, pos: OpenPosition, price: float, ts: datetime, reason: str, order_type: str,
              limit_price: float | None = None) -> None:
        long = pos.side == "long"
        self.exit_limits.pop(pos.position_id, None)
        fill = self.orders.submit(OrderRequest(
            symbol=pos.symbol, instrument_id=pos.instrument_id, side="sell" if long else "buy",
            position_side=pos.side, qty=pos.qty, order_type=order_type, reference_price=price,
            limit_price=(limit_price if limit_price is not None else pos.target) if order_type == "limit" else None,
            idempotency_key=f"{pos.position_id}:exit", purpose="exit", signal_id=pos.signal_id,
            metadata={"reason": reason},
        ), ts)
        gross = (fill.price - pos.entry_price) * pos.qty if long else (pos.entry_price - fill.price) * pos.qty
        fees = pos.entry_fees + fill.fees
        net = gross - fees
        self.store.close_position(pos, fill.price, ts, reason, gross, fees, pos.slippage + fill.slippage, net)
        del self.open[pos.symbol]
        self.day_net[pos.session_date] += net
        day = pos.session_date
        if self.day_net[day] <= -self.risk.max_daily_loss and day not in self._loss_limit_logged:
            self._loss_limit_logged.add(day)
            self.store.risk_event(day, "warning", "daily_loss_limit",
                                  f"Daily loss limit reached ({self.day_net[day]:.2f}); no new entries today",
                                  {"net": self.day_net[day]}, ts)

    # Routine rejections (no shorting, after cutoff, duplicates) stay on the signal record only.
    _RISK_RULES = {"daily_loss_limit", "max_trades_per_day", "max_open_positions", "stale_market_data",
                   "size_below_one_share", "size_below_minimum", "opened_through_stop"}

    def _note_block(self, day: date, reason: str, symbol: str, ts: datetime) -> None:
        if reason not in self._RISK_RULES:
            return
        self.store.risk_event(day, "info", reason, f"Signal for {symbol} not taken: {reason}", {"symbol": symbol}, ts)

    # --- reporting ------------------------------------------------------------
    def snapshot(self, now: datetime) -> dict:
        today = now.date()
        open_positions = [
            {"symbol": p.symbol, "side": p.side, "qty": p.qty, "entry": p.entry_price, "stop": p.stop,
             "target": p.target, "last": self.last_price.get(p.symbol),
             "unrealized": round(p.unrealized(self.last_price[p.symbol]), 2) if p.symbol in self.last_price else None}
            for p in self.open.values()
        ]
        ages = [(now - t).total_seconds() for t in self.last_tick_at.values()]
        return {
            "session_date": today,
            "data_ok": self.data_ok,
            "symbols_with_ticks": len(self.last_tick_at),
            "max_tick_age_s": round(max(ages), 1) if ages else None,
            "trades_today": self.day_trades[today],
            "realized_today": round(self.day_net[today], 2),
            **({"equity_scale": round(self.equity_scale(today), 4)} if self.account else {}),
            "open_positions": open_positions,
            "pending": sorted(self.pending),
            "last_prices": {k: v for k, v in self.last_price.items()},
        }
