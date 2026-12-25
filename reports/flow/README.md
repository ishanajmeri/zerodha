# Historical paper simulation

This run has incomplete candle coverage. It cannot establish portfolio performance over 2025 or 2026.

- `daily.csv` lists each regular NSE session from the project's holiday calendar, with available stock and index counts, the outcome for each strategy, and simulated net P&L in rupees. A blank on a truncated session means the session was skipped. A zero on a partial day describes only the available symbols.
- `trades.csv` contains the simulated fills, quantities, fees, exit reasons and net P&L. Slippage is embedded in execution prices.
- `coverage.csv` counts complete five-minute candles per instrument per day. A full regular session has 75 bars. Zero can mean no data or a stock that had yet to list.
- `news.json` contains eligible overnight order announcements from NSE, after excluding financial results. January 1, 2025 has no previous session in the local calendar and is part of the warm-up.
- `selection-bars.csv.gz` caches features for ranking stocks. Run `prepare` again after any candle changes.

## Method

The script uses the latest tradable Zerodha MIS universe and NIFTY 50. Stored pool decisions and leverage apply on dates with snapshots. For older dates the script uses current membership and leverage, prior daily bars where available and the five-minute screener. This introduces survivorship bias. The first 25 sessions supply history. Missing NIFTY 50 history prevents the drift market filters from passing.

The five-minute research engine models entries at the next bar using the existing cost and fill rules. It cannot resolve the five-second delay between order_fade and drift_short. A filled order_fade takes priority, then drift_short. Noise breakout has separate capital at 09:45. Drift late checks the unused drift allocation at 10:15. Momentum long can use one or both unused allocations at 10:45. Compounding uses simulated prior results from the configured start date.

## Reproduce

From the repository root with the project's virtual environment, PyYAML, running PostgreSQL and a working Kite login, run

```sh
bash scripts/backend-env.sh .venv/bin/python scripts/historical_flow.py backfill news prepare simulate
```

The import uses the existing historical upsert, so matching candle rows are refreshed. Completed request ranges are recorded in `import.jsonl` for resumption against this database. Simulations write only local reports. No trader process or order API is used.
