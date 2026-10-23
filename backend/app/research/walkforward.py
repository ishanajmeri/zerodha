"""Walk-forward parameter selection.

Sessions are split into consecutive folds: pick the best parameter set on `train`
sessions, then trade the next `test` sessions with it. Only the test-period trades
count toward the out-of-sample result, so parameter fitting can't flatter it.
"""

import itertools
from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd

from app.research.backtest import BacktestResult, RiskConfig, Trade, compute_metrics, prepare_bars, run_backtest
from app.research.costs import CostModel
from app.research.universe import InPlayFilter
from app.strategies import build_strategy


@dataclass
class Fold:
    train: tuple[date, date]
    test: tuple[date, date]
    params: dict[str, Any]
    train_metrics: dict
    test_metrics: dict


@dataclass
class WalkForwardResult:
    strategy_key: str
    folds: list[Fold]
    oos_trades: list[Trade]
    oos_metrics: dict


def param_grid(grid: dict[str, list]) -> list[dict]:
    keys = sorted(grid)
    return [dict(zip(keys, combo)) for combo in itertools.product(*(grid[k] for k in keys))] or [{}]


def _objective(res: BacktestResult, min_trades: int) -> float:
    m = res.metrics
    if m["trades"] < min_trades:
        return float("-inf")
    return m["net_pnl"]


def walk_forward(
    bars: pd.DataFrame,
    strategy_key: str,
    grid: dict[str, list],
    train_sessions: int,
    test_sessions: int,
    risk: RiskConfig | None = None,
    costs: CostModel | None = None,
    min_trades: int = 10,
    in_play: InPlayFilter | None = None,
) -> WalkForwardResult:
    risk = risk or RiskConfig.from_settings()
    sessions = sorted(bars["session_date"].unique())
    if len(sessions) < train_sessions + test_sessions:
        raise ValueError(f"Need at least {train_sessions + test_sessions} sessions, have {len(sessions)}")

    combos = param_grid(grid)
    prepared_cache: dict[tuple, pd.DataFrame] = {}

    def run(params, window):
        strategy = build_strategy(strategy_key, **params)
        fkey = tuple(sorted(strategy.feature_params().items()))
        if fkey not in prepared_cache:
            prepared_cache[fkey] = prepare_bars(bars, strategy)
        return run_backtest(bars, strategy, risk, costs, sessions=window, prepared=prepared_cache[fkey],
                            in_play=in_play)

    folds, oos_trades, oos_sessions, oos_skipped = [], [], [], Counter()
    start = 0
    while start + train_sessions + test_sessions <= len(sessions):
        train = sessions[start : start + train_sessions]
        test = sessions[start + train_sessions : start + train_sessions + test_sessions]
        scored = [(params, run(params, train)) for params in combos]
        best_params, best_train = max(scored, key=lambda s: _objective(s[1], min_trades))
        test_res = run(best_params, test)
        folds.append(Fold((train[0], train[-1]), (test[0], test[-1]), best_params, best_train.metrics, test_res.metrics))
        oos_trades += test_res.trades
        oos_sessions += test
        oos_skipped += test_res.skipped
        start += test_sessions

    return WalkForwardResult(strategy_key, folds, oos_trades, compute_metrics(oos_trades, oos_sessions, risk, oos_skipped))
