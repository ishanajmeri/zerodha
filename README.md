# Zerodha Intraday Bot — V1 scaffold

A safety-first starter for an NSE cash-equity intraday research and paper-trading system.

## Defaults
- `EXECUTION_MODE=paper`
- `LIVE_TRADING_ENABLED=false`
- `ALLOW_SHORT_SELLING=true` (strategy-level permission is not enough; broker/exchange eligibility checks are still required)
- ₹20,000 simulated capital
- ₹50 risk/trade default; ₹200 daily loss limit
- FastAPI + PostgreSQL + Docker Compose

**This scaffold does not place live orders.** It intentionally has no live order-placement implementation yet.

## Start locally
1. Copy `.env.example` to `.env`.
2. Start services:
   ```bash
   docker compose up --build
   ```
3. API health: http://localhost:8000/health
4. API config: http://localhost:8000/config/safety
5. PostgreSQL is exposed on `localhost:5433` (override with `POSTGRES_HOST_PORT`) for local development only.

## Milestone 2 — Zerodha read-only data
All Kite access goes through `ReadOnlyKite` (`backend/app/kite/client.py`), which exposes login, profile,
instruments and historical data only — no order APIs.

1. Put `KITE_API_KEY` / `KITE_API_SECRET` in `.env` and `docker compose up --build -d`.
2. Log in (daily — Kite tokens expire at 06:00 IST): open http://127.0.0.1:8000/auth/kite/login
3. Check: `curl http://127.0.0.1:8000/auth/kite/status`
4. Instrument master: `docker compose run --rm api python -m app.cli sync-instruments`
5. Candles: `docker compose run --rm api python -m app.cli backfill --symbols RELIANCE,INFY --timeframe 5m --from 2026-07-01`
6. Progress: `curl http://127.0.0.1:8000/data/status`

Schema changes go in `backend/sql/NNN_*.sql`; they are applied once each at API startup
(or `python -m app.cli migrate`). The NSE holiday calendar lives in `backend/data/nse_holidays.json`
and must be extended from the official NSE circular each year — unknown years fail closed.

Tests: `docker compose run --rm -e TEST_DATABASE_URL=postgresql://trading:trading_dev_only@db:5432/trading_bot_test api pytest -q`
(without `TEST_DATABASE_URL` the database integration tests are skipped).

## Milestone 3 — Strategy research and backtesting
Strategies (`backend/app/strategies/`): `drift_short` (see below). ORB, VWAP momentum, trend pullback and the
repo strategies were researched and removed: none beat costs.
They only emit signals; the backtester (`backend/app/research/backtest.py`) fills at the next bar's open,
sizes from the risk budget, applies Zerodha intraday charges (`research/costs.py`) and slippage,
assumes stop-before-target inside a bar, exits by 14:50, and enforces the daily risk limits.

```bash
docker compose run --rm api python -m app.cli backtest --strategy drift_short --symbols INOXWIND,NCC,HUDCO --from 2025-01-01 --allow-shorts --save
docker compose run --rm api python -m app.cli walk-forward --strategy drift_short --symbols INOXWIND,NCC,HUDCO \
    --from 2025-01-01 --allow-shorts --grid stop_pct=1.5,2,3 --train 60 --test 20
```
`--allow-shorts` is a research flag that assumes every symbol is shortable intraday. Judge strategies on
walk-forward out-of-sample results, not on a single backtest.

## Milestone 4 — Live-data paper trading + dashboard
Services: `db`, `api` (FastAPI, :8000), `trader` (paper trader), `dashboard` (Next.js, http://127.0.0.1:3000).

- **trader** (`backend/app/trading/run.py`) sleeps outside market hours, and on each NSE trading day: waits for a
  Kite session, back-fills warm-up candles, recovers any open paper positions from the database, streams Kite ticks,
  builds 1m and strategy-timeframe candles, runs the strategy on completed bars, and paper-fills through the single
  order gateway (`trading/execution.py`). Stops/targets are checked on every tick; open positions raise a dashboard warning at 14:45 and everything is closed at 14:50;
  new entries are blocked when market data goes stale. The same risk rules as the backtester (`trading/risk.py`).
- **Shorts** are taken only if `ALLOW_SHORT_SELLING=true` *and* the symbol is marked eligible:
  `docker compose run --rm api python -m app.cli short-eligible --symbols SBIN,INFY` (from Zerodha's MIS list).
- **Replay** a stored day through the identical pipeline (results appear as a separate run in the dashboard):
  `docker compose run --rm api python -m app.cli backfill --symbols RELIANCE --timeframe 1m --from 2026-10-09 --to 2026-10-09`
  then `docker compose run --rm api python -m app.trading.run replay --date 2026-10-09`.
- **Live execution** has an adapter slot (`LiveExecutor`) that refuses to construct while V1 safety settings hold.

Daily routine once credentials are in `.env`:
1. `docker compose up -d --build` (once; services restart themselves).
2. Each trading morning before 09:15 IST, log in at http://127.0.0.1:8000/auth/kite/login (tokens expire 06:00 IST).
3. Watch http://127.0.0.1:3000 — trader status, open positions, today's P&L, signals and risk events.

Configure the universe/strategy in `.env` (`TRADING_SYMBOLS`, `TRADING_STRATEGY`, `TRADING_STRATEGY_PARAMS`) and
restart the trader: `docker compose up -d trader`.

## First milestone
This milestone is complete when the API starts, PostgreSQL passes its health check, schema initializes, and safety tests pass.

## Next milestones
1. Zerodha login/session handling and instrument-master sync (read-only).
2. Historical candle downloader and market-session calendar.
3. Candle/feature pipeline and strategy interfaces.
4. Backtest engine with fees/slippage.
5. Live-data paper executor.
6. Dashboard.
7. Operational validation; only then design a separate, explicitly gated live executor.

## Important notes
- Never commit `.env`, API secrets, access tokens, or production credentials.
- Do not use the API secret in the browser.
- Before live order placement is implemented, verify current Zerodha/Kite Connect requirements, static-IP whitelisting, market-protection parameters, order types, and applicable exchange/regulatory requirements.
- NSE cash intraday short positions must be closed within the permitted session and are subject to instrument/broker restrictions.

## Intraday-drift short (current paper strategy)
Some stocks keep drifting lower during market hours while making their gains overnight; the ones that did so most
over the last 20 sessions tend to continue. `drift_short` + the screener (`TRADING_IN_PLAY_RANK=drift`) shorts the
2 weakest with a sell limit at the 09:15 close (valid for the 09:20 bar only, no chasing), a stop just above the
09:15 candle's high (at least 1% away; or a fixed 2% with `"stop": "pct"`), covers
at 14:50, skips stocks trading under ₹30 crore/day (`TRADING_IN_PLAY_MIN_TURNOVER_CR`), skips stocks that gapped down more than 0.5%, and only trades on days
Nifty 50 opened at or below the previous close (`TRADING_MARKET_SYMBOL`, `TRADING_IN_PLAY_MAX_MARKET_GAP_PCT=0`).
Nifty 50 is a data-only instrument (migration 005); backfill it like a stock: `backfill --symbols "NIFTY 50"`.

```bash
docker compose run --rm api python -m app.cli backtest --strategy drift_short --symbols "$SYMBOLS" --from 2025-01-01 \
    --allow-shorts --max-trades 2 --risk-per-trade 100 --in-play-top 2 --in-play-min-rvol 0 --in-play-rank drift \
    --in-play-max-drift -0.10 --in-play-min-signed-gap -0.5 --market-symbol "NIFTY 50" --in-play-max-market-gap 0
```
Results are sensitive to slippage (break-even around 5 bp per side). Shorting needs each stock on Zerodha's MIS list;
`short-eligible` marks are what the paper trader trusts, so verify them before any live use.
