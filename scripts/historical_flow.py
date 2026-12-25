"""Run from the repository root with PyYAML installed in the backend environment.

bash scripts/backend-env.sh .venv/bin/python scripts/historical_flow.py backfill news prepare simulate

Backfill checkpoints completed requests. Rebuild the screen cache with prepare after any data changes.
Only the import step writes to Postgres. Reports use the five-minute research engine, not tick replay.
"""
import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from time import sleep

from app.market.calendar import IST, SESSION_CLOSE, trading_days
from app.market.news import fetch_announcements, order_wins, overnight_window

OUT = Path("reports/flow")
START = date(2025, 1, 1)
now = datetime.now(IST)
END = min(date(2026, 12, 31), now.date() - timedelta(days=int(now.time() < SESSION_CLOSE)))
DAYS = trading_days(START, END)


def news():
    path = OUT / "news.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    # No January 1 overnight window in the project's calendar. The screener
    # requires 25 earlier sessions, so that date cannot qualify anyway.
    pending = [d for d in DAYS[1:] if str(d) not in data]
    for i in range(0, len(pending), 5):
        batch = pending[i:i+5]
        try:
            rows = fetch_announcements(overnight_window(batch[0])[0].date(), batch[-1])
            if not rows:
                raise ValueError("empty NSE reply")
            for d in batch:
                data[str(d)] = sorted(order_wins(rows, *overnight_window(d)))
            path.write_text(json.dumps(data, indent=1))
            print(batch[-1], len(rows), len(data), flush=True)
        except Exception as exc:
            print(batch, type(exc).__name__, flush=True)
        sleep(1)


def universe():
    from app.market.pool import latest_pool
    from app.config import settings
    snapshot, stocks = latest_pool(DAYS[-1], tradable_only=True)
    print("MIS snapshot", snapshot, len(stocks), flush=True)
    return [settings.trading_market_symbol, *stocks]


def backfill():
    from app.config import settings
    from app.kite.auth import authenticated_client
    from app.kite.historical import _Throttle, backfill_symbol, chunk_range, TIMEFRAMES
    from kiteconnect.exceptions import TokenException

    kite = authenticated_client()
    throttle = _Throttle(settings.kite_historical_min_interval_seconds)
    checkpoint = OUT / "import.jsonl"
    done = set(checkpoint.read_text().splitlines()) if checkpoint.exists() else set()
    stocks = universe()
    failed = []
    for symbol in stocks:
        intervals = ["5m"] if symbol == stocks[0] else ["1d", "5m"]
        chunks = [(tf, a, b) for tf in intervals
                  for a, b in chunk_range(START, DAYS[-1], TIMEFRAMES[tf].max_days_per_request)]
        for tf, start, end in chunks:
            key = json.dumps([symbol, tf, str(start), str(end)])
            if key in done:
                continue
            try:
                result = backfill_symbol(kite, symbol, tf, start, end, throttle)
            except TokenException:
                raise
            except Exception as exc:
                failed.append(key)
                print(key, type(exc).__name__, flush=True)
                continue
            print(key, result.stored, result.rejected, flush=True)
            with checkpoint.open("a") as out:
                print(key, file=out)
    if failed:
        raise RuntimeError(f"{len(failed)} failed imports. Run backfill again to retry them.")


def strategies():
    import yaml
    from unittest.mock import patch
    from app.config import Settings
    from app.strategies import build_strategy
    from app.trading import run, risk

    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    for name in ("trader-fade", "trader", "trader-noise", "trader-drift-late", "trader-momentum"):
        with patch.dict("os.environ", {k: str(v) for k, v in services[name]["environment"].items()}):
            cfg = Settings()
        with patch.object(run, "settings", cfg), patch.object(risk, "settings", cfg):
            flt = run.in_play_from_settings()
            sizing = risk.RiskConfig.from_settings(allow_shorts=cfg.allow_short_selling)
        strategy = build_strategy(cfg.trading_strategy, **json.loads(cfg.trading_strategy_params))
        assert cfg.trading_timeframe == "5m" and flt.top_n == 1 and sizing.max_trades_per_day == 1
        yield cfg, strategy, flt, sizing


def prepare():
    import pandas as pd
    from app.db import connect
    from app.research.data import load_bars
    from app.research.indicators import add_features

    slots = {flt.select_bar - 1 for _, _, flt, _ in strategies()}
    stocks = universe()
    with connect() as conn:
        available = {r["symbol"] for r in conn.execute("""
            SELECT DISTINCT i.tradingsymbol AS symbol FROM instruments i
            JOIN candles c ON c.instrument_id=i.id WHERE c.timeframe='5m' AND c.is_complete
            AND i.exchange='NSE'""")}
    coverage, screens = {}, []
    for i, symbol in enumerate(stocks):
        if symbol not in available:
            continue
        bars = load_bars([symbol], "5m", START, DAYS[-1])
        bars = bars[bars.session_date.isin(DAYS)].reset_index(drop=True)
        if bars.empty:
            continue
        coverage[symbol] = bars.groupby("session_date").size()
        f = add_features(bars)
        # Only rank an entry bar when it is present at the intended clock time.
        slot_minutes = f.ts.dt.hour * 60 + f.ts.dt.minute - (9 * 60 + 15)
        screens.append(f[f.bar_index.isin(slots) & (slot_minutes == 5 * f.bar_index)].copy())
        if i % 50 == 0:
            print(i, symbol, flush=True)
    counts = pd.DataFrame(coverage).reindex(index=DAYS, columns=stocks).fillna(0).astype(int)
    counts.to_csv(OUT / "coverage.csv", index_label="session")
    pd.concat(screens, ignore_index=True).to_csv(OUT / "selection-bars.csv.gz", index=False)


def idle_pools(cfg, entered):
    lenders = cfg.trading_share_capital_with_list
    if not lenders:
        return 1
    free = sum(entered.isdisjoint(group.split("|")) for group in lenders)
    return free if cfg.trading_pool_idle_capital else min(1, free)


def apply_pool(rows, market):
    """Use recorded pools when present, reconstruct older opens from prior daily bars."""
    import pandas as pd
    from app.db import connect
    from app.trading.run import pool_filter_from_settings

    flt = pool_filter_from_settings()
    with connect() as conn:
        stored = conn.execute("""
            SELECT pool_date, symbol, selected, mis_leverage FROM stock_pool
            WHERE pool_date BETWEEN %s AND %s ORDER BY pool_date
        """, (START, DAYS[-1])).fetchall()
        # Window ends at the preceding session, excluding today's volume and close.
        daily = conn.execute("""
            SELECT i.tradingsymbol AS symbol,
                   (c.candle_start AT TIME ZONE 'Asia/Kolkata')::date AS session_date,
                   lag(c.close::float8) OVER w AS price,
                   avg(c.close::float8*c.volume/1e7) OVER w AS turnover,
                   count(*) OVER h AS prior
            FROM candles c JOIN instruments i ON c.instrument_id=i.id
            WHERE c.timeframe='1d' AND c.is_complete AND i.exchange='NSE'
            WINDOW w AS (PARTITION BY c.instrument_id ORDER BY c.candle_start
                         ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING),
                   h AS (PARTITION BY c.instrument_id ORDER BY c.candle_start
                         RANGE BETWEEN INTERVAL '60 days' PRECEDING AND INTERVAL '1 day' PRECEDING)
        """).fetchall()
    days = {r["pool_date"] for r in stored}
    selected = {(r["pool_date"], r["symbol"]) for r in stored if r["selected"]}
    leverage = {(r["pool_date"], r["symbol"]): float(r["mis_leverage"] or 1) for r in stored}
    if daily:
        stats = pd.DataFrame(daily)
        stats["eligible"] = (stats.price.between(flt.min_price, flt.max_price)
                             & (stats.turnover >= flt.min_turnover_cr) & (stats.prior >= flt.min_sessions))
        rows = rows.merge(stats[["symbol", "session_date", "eligible"]], how="left",
                          on=["symbol", "session_date"], validate="many_to_one")
        rows = rows[rows.eligible.isna() | rows.eligible.eq(True) | rows.session_date.isin(days)
                    | rows.symbol.eq(market)]
    keep = [s == market or d not in days or (d, s) in selected for d, s in zip(rows.session_date, rows.symbol)]
    return rows.loc[keep], leverage


def selected_sessions():
    from collections import defaultdict
    import pandas as pd
    from app.research.data import load_bars
    from app.research.indicators import add_features
    from app.research.universe import select_in_play
    from app.trading.run import mis_leverage

    counts = pd.read_csv(OUT / "coverage.csv", index_col=0)
    rows = pd.read_csv(OUT / "selection-bars.csv.gz", keep_default_na=False, na_values=[""])
    rows["session_date"] = pd.to_datetime(rows.session_date).dt.date
    if list(counts.index) != list(map(str, DAYS)):
        raise ValueError("Date range changed. Run prepare before simulate.")
    wins = json.loads((OUT / "news.json").read_text())
    traders = list(strategies())
    rows, recorded_lev = apply_pool(rows, traders[0][0].trading_market_symbol)
    picks, needed, frames = {}, defaultdict(set), {}
    for cfg, strategy, flt, risk in traders:
        subset = rows[rows.bar_index == flt.select_bar - 1]
        if strategy.needs_order_wins:
            subset = subset[[s in wins.get(str(d), ()) for s, d in zip(subset.symbol, subset.session_date)]]
        selection = select_in_play(subset, flt)
        picks[strategy.key] = selection
        for day, (symbol,) in selection.items():
            needed[symbol].add(day)
    for symbol, dates in needed.items():
        bars = load_bars([symbol], "5m", START, max(dates))
        f = add_features(bars[bars.session_date.isin(DAYS)].reset_index(drop=True))
        for day, frame in f[f.session_date.isin(dates)].groupby("session_date"):
            frames[symbol, day] = frame
    leverage = mis_leverage(list(needed), DAYS[-1])
    return counts, traders, picks, frames, recorded_lev, leverage, wins


def simulate():
    from dataclasses import replace
    import pandas as pd
    from app.research.backtest import run_backtest

    counts, traders, picks, frames, recorded_lev, leverage, wins = selected_sessions()
    daily, trades = [], []
    compounded = 0
    for i, day in enumerate(DAYS):
        coverage = counts.loc[str(day)]
        record = dict(session=day, stocks=int((coverage.iloc[1:] > 0).sum()),
                      full_75_bars=int((coverage.iloc[1:] == 75).sum()),
                      index_bars=coverage.iloc[0], news_available=str(day) in wins)
        # 72 bars reach the 15:15 close of the 15:10 bar. The engine
        # uses session_end if there is no following 15:15 open.
        if coverage.max() < 72:
            daily.append(dict(**record, status="truncated session"))
            continue
        record["status"] = "warm-up" if i < 25 else "partial universe" if record["stocks"] < len(coverage)-1 else "screened"
        entered = set()
        net = 0
        for cfg, strategy, flt, risk in traders:
            key = strategy.key
            pools = idle_pools(cfg, entered)
            selected = picks[key].get(day)
            if not pools:
                record[key] = "capital used"
            elif strategy.needs_order_wins and str(day) not in wins:
                record[key] = "news unavailable"
            elif key in ("drift_short", "drift_late") and (not record["index_bars"] or
                    not i or not counts.iloc[i-1, 0]):
                record[key] = "missing index history"
            elif not selected:
                record[key] = "no pick"
            else:
                symbol, = selected
                frame = frames[symbol, day]
                if (frame.ts.iloc[-1] + timedelta(minutes=5)).time() < risk.force_exit_by:
                    record[key] = symbol + " incomplete candles"
                    continue
                scale = 1
                if cfg.trading_compound_since and day >= cfg.trading_compound_since:
                    scale = max(0, cfg.trading_account_capital_inr + compounded) / (
                        cfg.trading_account_sized_for_inr or cfg.trading_account_capital_inr)
                if not scale:
                    record[key] = "no equity"
                    continue
                sizing = replace(risk, capital=risk.capital * scale * pools,
                                 risk_per_trade=risk.risk_per_trade * scale * pools,
                                 leverage=min(risk.leverage, recorded_lev.get((day, symbol), leverage.get(symbol, 1))))
                result = run_backtest(frame, strategy, sizing, prepared=frame)
                if not result.trades:
                    record[key] = symbol + " no fill or signal"
                    continue
                trade, = result.trades
                entered.add(key)
                record[key] = symbol
                net += trade.net_pnl
                trades.append(dict(strategy=key, pools=pools, **vars(trade)))
        if cfg.trading_compound_since and day >= cfg.trading_compound_since:
            compounded += net
        daily.append(dict(**record, trades=len(entered), net_inr=round(net, 2)))
    pd.DataFrame(daily).to_csv(OUT / "daily.csv", index=False)
    pd.DataFrame(trades).to_csv(OUT / "trades.csv", index=False)
    print(len(daily), "sessions", len(trades), "trades")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("steps", nargs="+", choices=["backfill", "news", "prepare", "simulate"])
    OUT.mkdir(parents=True, exist_ok=True)
    for step in parser.parse_args().steps:
        globals()[step]()
