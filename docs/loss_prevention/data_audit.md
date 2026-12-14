# Momentum Long Loss Prevention: repository and data audit

Date: 2026-12-09. Branch `daily-screener-drift-short` (b83b4c5). Scope: task 3 of the pasted spec. No code built.

## 1. The spec's assumptions vs the repository

| Spec says | Repository actually has |
|---|---|
| ₹20k capital, ₹50-100 risk, ₹200 daily loss | trader-momentum: ₹1.25L pot (₹2.5L when both lender pots are idle), `RISK_PER_TRADE_INR` 2500, `MAX_DAILY_LOSS_INR` 2500 (docker-compose.yml) |
| 2 concurrent positions, 3-5 trades/day | `MAX_TRADES_PER_DAY` 1, `MAX_OPEN_POSITIONS` 1. momentum_long takes at most one trade a day by design |
| 5m primary, 1m/15m/daily context | Strategy runs on 5m; entry is the close of bar 17 (10:40-10:45). 1m is used for paper fills |
| Strategy has trailing stop | `stop_pct` 1.5, `target_pct` 5, breakeven lock 0.8/0.25, giveback lock 3%/35%, exit by 15:15 |
| Separate model layer can veto entries | `PaperSession` already applies screener skip rules (v3: `skip_recent_drop_pct` 0.3, `skip_quiet_range_pct` 2.0) |
| Live execution disabled | True: config guard refuses `EXECUTION_MODE=live`; the live executor raises |

The spec's risk numbers must not be applied. They would cut position size roughly 25x and contradict the current paper setup.

## 2. Architecture (relevant parts)

- `backend/app/strategies/momentum_long.py`: `on_bar` (entry rules at bar 17), `manage` (profit-lock stop via `base.profit_lock_stop`).
- `backend/app/scanner/`, `backend/app/research/screened.py`: daily screener; ranks 10:45 qualifiers by rvol, passes the top one.
- `backend/app/research/backtest.py`, `walkforward.py`, `costs.py`: engine backtest with Zerodha cost model, 3 bps slippage, price-lock-aware fills.
- `backend/app/trading/session.py`, `execution.py`, `risk.py`, `store.py`: paper session, fills, per-trader risk limits, persistence.
- `backend/app/kite/historical.py`: Kite historical backfill with rate limiting, candle validation, session alignment, 1m/3m/5m/15m/1d timeframes.
- `backend/app/market/calendar.py` + `backend/data/nse_holidays.json`: holidays and session handling.
- `dashboard/`: Next.js views for trades, signals, positions, performance, backtests, scanner.

The spec's data-collection section (backfill, dedup, holiday handling, retry, rate limits, no fake candles) **already exists** in `kite/historical.py` and `candle_ingestion_state`.

## 3. Database (PostgreSQL `trading_bot`, migrations `backend/sql/001-011`)

Candle coverage (queried 2026-12-09):

| timeframe | rows | instruments | from | to |
|---|---|---|---|---|
| 1m | 3.28M | 749 | 2026-10-22 | 2026-12-09 |
| 5m | 19.6M | 1,647 | 2025-01-01 | 2026-12-09 |
| 15m | 5.38M | 500 | 2025-01-01 | 2026-10-22 (stale) |
| 1d | 117k | 1,754 | 2025-06-18 | 2026-12-07 |

Other tables that map onto the spec's tables:

| Spec table | Reuse |
|---|---|
| `market_features` | Not needed: features are computed from `candles` in the engine (`research/indicators.py`, session context). Storing them adds a copy that can drift from the engine |
| `trade_feature_snapshots` (ENTRY) | `signals.rationale` (jsonb) + `trades.metadata` (jsonb) already hold entry context |
| `trade_decisions` | `signals.status` (`executed`/`rejected`/`expired`) + `signals.decision_reason` |
| `trade_labels` | `trades.net_pnl`, `exit_reason`, `initial_risk`; `backtest_trades` for engine history |

Instruments: 3,696 rows, 747 with an NSE `industry` (22 industries). Only one index is stored: **NIFTY 50**. Sector indices and India VIX are not in the DB (they were fetched from Kite into scratch for the 2026-12-09 tree study).

Paper trade records: momentum_long has **9 paper trades** (2026-11-05 to 2026-12-09, +₹5,558). All traders together: 35 paper trades.

## 4. The two CSV files

`research/momentum_long_losers.csv` and `research/momentum_long_winners.csv` are staged in git but not committed. They are engine-backtest exports, not live or paper trades.

| | losers | winners |
|---|---|---|
| rows | 122 | 201 |
| dates | 2025-02-11 to 2026-12-07 | 2025-01-08 to 2026-12-02 |
| net | -₹177,424 | +₹305,143 |
| exit reasons | stop 71, time_exit 43, session_end 8 | stop 96 (profit-lock stops), time_exit 79, target 17, session_end 9 |
| empty cells | 0 | 2 |
| duplicate days | 0 | 0 |

Columns (both files, 20): `day, symbol, industry, qty, entry, exit, reason, net, move_pct, minutes_held, best_gain_pct, up_from_open_pct_at_1045, gap_pct, rel_volume, above_vwap_pct, last_15min_pct, avg_range_3d_pct, nifty_at_1045_pct, nifty_during_trade_pct, close_vs_entry_pct`.

Data-quality issues:
- **Look-ahead columns.** `best_gain_pct`, `nifty_during_trade_pct`, `close_vs_entry_pct`, `move_pct`, `minutes_held`, `exit`, `reason` are known only after entry. Any entry model trained with them is invalid.
- **323 trades, ~126 losers.** That is far too few for an ML model with dozens of features. The 2026-12-09 forest on 331 trades and 67 features had out-of-sample AUC 0.46-0.51.
- Winners start four weeks before losers (2025-01-08 vs 2025-02-11). The two files may come from slightly different runs; regenerate both from one engine run before any use.
- `qty` reflects ₹1.25L sizing; `net` is not comparable with the spec's ₹20k sizing.
- No survivorship-bias protection: the universe is today's pool rebuilt per day from candles that exist; delisted names are missing.

## 5. What has already been tested on these trades

Each of the spec's three responsibilities has been tested, on the same engine and the same trades, and none survived out of sample:

1. **Entry loss prediction.** ~200 entry measures (stock, sector, NIFTY, breadth, history, streaks, calendar), shuffle tests, two-factor cells, ChatGPT-suggested filters, and on 2026-12-09 a decision tree / random forest with India VIX and real Kite sector indices. Walk-forward skip policies lost ₹8k-₹60k; AUC ≈ 0.5. Only two rules held and both are already in v3 (`skip_recent_drop_pct`, `skip_quiet_range_pct`).
2. **Early loss detection.** Exits on no follow-through after 15-60 min, NIFTY/sector falling, conditional time stops 11:30-14:45, fixed rupee loss caps, tighter stops 0.75-1.25%, percent trailing stops, breakevens. Every one lost money in at least one year. Trades that go 1% against still recover 22% of the time and those recoveries were worth +₹44.8k.
3. **Market regime.** NIFTY gap, NIFTY 10:45 return, VIX, breadth, rolling follow-through of all qualifiers, strategy streaks. The one real separator (NIFTY gap-up days: 47% losers vs 30%) is still profitable in total; skipping those days costs ₹25.6k.

Conclusion from that work: the remaining momentum losers are indistinguishable from random at the time of entry. Momentum's profit comes from a few large winners that look the same as the losers at 10:45.

## 6. Missing features and gaps (if work continues anyway)

- Sector indices and India VIX are not stored (only NIFTY 50).
- 15m candles stop at 2026-10-22 (5m can be resampled, so this does not matter for momentum).
- 1m candles exist only from 2026-10-22, so 1m intra-trade studies cover about 7 weeks.
- No point-in-time universe or delisting history.
- The what-if harness (`scripts/whatif.sh`, `backend/app/research/whatif/`) noted in project memory is **not on this branch**. It is the right tool for testing any new skip/exit rule and should be restored before more rule tests.

## 7. Required migrations

None for the existing features. A loss-prevention layer as specified would need only a `paper_decisions`-style table if it ran in shadow mode; `signals.rationale` and `decision_reason` could carry the same data without a migration.

## 8. Recommendation

Do not build parts B onward (model, early-loss exits, regime detector) as specified. The earlier tests above already ran what they describe on this data, and it lost money out of sample. More model building would fit noise.

Better uses of the same effort:
- **More paper data.** 9 paper momentum trades is too few to judge anything. A useful threshold is ~100 paper trades to compare paper results against the engine.
- **A shadow logger only** (optional, cheap): write the entry features already in `signals.rationale` plus 5/15/30/60-minute marks for each paper trade, with no veto. Revisit a model when there are 3-4x more trades than today.
- Restore the what-if harness so any future idea is a 4-second test across all traders and both years.
