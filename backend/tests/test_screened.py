from datetime import date

import pandas as pd

from app.research.backtest import RiskConfig, run_backtest
from app.research.indicators import add_features
from app.research.universe import InPlayFilter
from app.strategies import build_strategy
from tests.bars import random_walk


def test_screened_backtest_matches_the_full_backtest(monkeypatch):
    from app.research import screened

    syms = ["A", "B", "C", "D"]
    data = {s: random_walk(s, date(2026, 6, 1), date(2026, 9, 30), seed=i) for i, s in enumerate(syms)}
    monkeypatch.setattr(screened, "load_bars", lambda symbols, tf, start, end: data[symbols[0]][
        (data[symbols[0]]["session_date"] >= start) & (data[symbols[0]]["session_date"] <= end)])
    strat = build_strategy("drift_short", entry="market", stop="structure")
    flt = InPlayFilter(top_n=2, min_rvol=0, rank_by="drift")
    risk = RiskConfig.from_settings(allow_shorts=True)
    start, end = date(2026, 8, 3), date(2026, 9, 30)
    got, _ = screened.screened_backtest(syms, start, end, strat, flt, risk)

    full = pd.concat([add_features(data[s]) for s in syms])
    full = full[full["session_date"] >= start].sort_values(["ts", "symbol"], kind="stable").reset_index(drop=True)
    want = run_backtest(full, strat, risk, prepared=full, in_play=flt)
    assert len(got.trades) == len(want.trades) > 0
    assert [(t.symbol, t.entry_time, round(t.net_pnl, 6)) for t in got.trades] == \
           [(t.symbol, t.entry_time, round(t.net_pnl, 6)) for t in want.trades]
