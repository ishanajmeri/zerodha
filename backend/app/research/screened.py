"""Backtest an in-play strategy over a large universe without loading it all at once.

Pass 1 loads one stock at a time and keeps only its selection-bar rows (what the screener ranks);
the screener then picks each day's stocks. Pass 2 reloads just the picked stocks and keeps their
picked days, plus the market index's candles (market filter, and so every session counts), and runs
the regular engine. Same result as run_backtest(..., in_play=flt) on the full universe, at a fraction
of the memory.
"""

from datetime import date, timedelta

import pandas as pd

from app.research.backtest import BacktestResult, run_backtest
from app.research.data import load_bars
from app.research.indicators import add_features
from app.research.universe import InPlayFilter, select_in_play
from app.strategies.base import Strategy
from app.trading.risk import RiskConfig

WARMUP_DAYS = 70  # calendar days before `start`: 20+ sessions for rvol, drift, turnover and history


def _prepared(symbol: str, start: date, end: date, strategy: Strategy) -> pd.DataFrame:
    bars = load_bars([symbol], "5m", start - timedelta(days=WARMUP_DAYS), end)
    if bars.empty:
        return bars
    f = add_features(bars.sort_values("ts").reset_index(drop=True), **strategy.feature_params())
    return f[f["session_date"] >= start]


def screened_selection(symbols: list[str], start: date, end: date, strategy: Strategy,
                       flt: InPlayFilter) -> dict[date, list[str]]:
    rows = []
    for sym in symbols + ([flt.market_symbol] if flt.market_symbol else []):
        f = _prepared(sym, start, end, strategy)
        if not f.empty:
            rows.append(f[f["bar_index"] == flt.select_bar - 1])
    return select_in_play(pd.concat(rows, ignore_index=True), flt) if rows else {}


def screened_backtest(symbols: list[str], start: date, end: date, strategy: Strategy, flt: InPlayFilter,
                      risk: RiskConfig | None = None) -> tuple[BacktestResult, dict[date, list[str]]]:
    selection = screened_selection(symbols, start, end, strategy, flt)
    by_symbol: dict[str, set[date]] = {}
    for d, syms in selection.items():
        for s in syms:
            by_symbol.setdefault(s, set()).add(d)
    frames = []
    for sym, days in by_symbol.items():
        f = _prepared(sym, start, end, strategy)
        frames.append(f[f["session_date"].isin(days)])
    if flt.market_symbol:
        frames.append(_prepared(flt.market_symbol, start, end, strategy))
    frame = pd.concat(frames, ignore_index=True).sort_values(["ts", "symbol"], kind="stable").reset_index(drop=True)
    risk = risk or RiskConfig.from_settings(allow_shorts=True)
    return run_backtest(frame, strategy, risk, prepared=frame, in_play=flt), selection
