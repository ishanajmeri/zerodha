"""Operational commands. Run inside the api container:

    docker compose run --rm api python -m app.cli migrate
    docker compose run --rm api python -m app.cli sync-instruments
    docker compose run --rm api python -m app.cli backfill --symbols RELIANCE,INFY --timeframe 5m --from 2026-07-01
"""

import argparse
import logging
import sys
from datetime import date, datetime

from app.config import settings
from app.market.calendar import IST


def _cmd_migrate(_args) -> None:
    from app.migrate import run_migrations

    applied = run_migrations()
    print(f"Applied: {', '.join(applied)}" if applied else "Schema up to date")


def _cmd_sync_instruments(_args) -> None:
    from app.kite.auth import authenticated_client
    from app.kite.instruments import sync_instruments

    print(sync_instruments(authenticated_client()))


def _cmd_build_pool(args) -> None:
    from app.kite.auth import authenticated_client
    from app.market.pool import build_pool
    from app.trading.run import pool_filter_from_settings

    day = args.date or datetime.now(IST).date()
    selected = build_pool(authenticated_client(), day, pool_filter_from_settings())
    print(f"Pool for {day}: {len(selected)} stocks")
    print(",".join(selected))


def _symbols(raw: str) -> list[str]:
    """Comma-separated symbols, or "pool": every stock on the MIS list in the latest stored pool."""
    if raw.strip().lower() == "pool":
        from app.market.pool import latest_pool

        found = latest_pool(datetime.now(IST).date(), tradable_only=True)
        if found is None:
            print("No stock pool stored yet; run build-pool first", file=sys.stderr)
            sys.exit(1)
        return found[1]
    return [s.strip().upper() for s in raw.split(",") if s.strip()]


def _cmd_backfill(args) -> None:
    from app.kite.auth import authenticated_client
    from app.kite.historical import _Throttle, backfill_symbol

    kite = authenticated_client()
    throttle = _Throttle(settings.kite_historical_min_interval_seconds)
    end = args.to or datetime.now(IST).date()
    failed = []
    for symbol in _symbols(args.symbols):
        try:
            r = backfill_symbol(kite, symbol, args.timeframe, args.start, end, throttle=throttle)
            print(f"{symbol} {args.timeframe}: stored={r.stored} requests={r.requests} rejected={r.rejected or 0}")
        except LookupError as e:
            failed.append(symbol)
            print(f"{symbol}: {e}", file=sys.stderr)
    if failed:
        sys.exit(1)


def _cmd_session(_args) -> None:
    from app.kite.auth import current_session

    s = current_session()
    if s is None:
        print("No valid Kite session. Log in at http://127.0.0.1:8000/auth/kite/login")
        sys.exit(1)
    print(f"Logged in as {s['user_id']} until {s['expires_at'].astimezone(IST):%Y-%m-%d %H:%M} IST")


def _parse_value(raw: str):
    for cast in (int, float):
        try:
            return cast(raw)
        except ValueError:
            pass
    return {"true": True, "false": False}.get(raw.lower(), raw)


def _parse_pairs(pairs: list[str], multi: bool) -> dict:
    out = {}
    for pair in pairs or []:
        key, _, value = pair.partition("=")
        out[key] = [_parse_value(v) for v in value.split(",")] if multi else _parse_value(value)
    return out


def _load(args):
    from app.research.data import load_bars

    symbols = _symbols(args.symbols)
    if getattr(args, "market_symbol", None) and args.market_symbol not in symbols:
        symbols.append(args.market_symbol)  # data only for the market filter
    end = args.to or datetime.now(IST).date()
    bars = load_bars(symbols, args.timeframe, args.start, end)
    if bars.empty:
        print("No candles in that range; run backfill first", file=sys.stderr)
        sys.exit(1)
    missing = set(symbols) - set(bars["symbol"])
    if missing:
        print(f"Warning: no candles for {', '.join(sorted(missing))}", file=sys.stderr)
    return bars, end


def _print_metrics(m: dict) -> None:
    for k, v in m.items():
        print(f"  {k:20} {v}")


def _risk(args):
    from app.research.backtest import RiskConfig

    overrides = {"allow_shorts": args.allow_shorts}
    for arg, field in (("max_trades", "max_trades_per_day"), ("max_open", "max_open_positions"),
                       ("risk_per_trade", "risk_per_trade")):
        if getattr(args, arg) is not None:
            overrides[field] = getattr(args, arg)
    return RiskConfig.from_settings(**overrides)


def _in_play(args):
    from app.research.universe import InPlayFilter

    if not args.in_play_top:
        return None
    return InPlayFilter(top_n=args.in_play_top, select_bar=args.in_play_bar, min_rvol=args.in_play_min_rvol,
                        min_abs_gap_pct=args.in_play_min_gap, rank_by=args.in_play_rank,
                        max_drift_pct=args.in_play_max_drift, min_signed_gap_pct=args.in_play_min_signed_gap,
                        max_market_gap_pct=args.in_play_max_market_gap, market_symbol=args.market_symbol,
                        min_turnover_cr=args.in_play_min_turnover, min_price=args.in_play_min_price,
                        max_price=args.in_play_max_price, min_sessions=args.in_play_min_sessions,
                        exclude_symbols=tuple(s.strip().upper() for s in args.in_play_exclude.split(",") if s.strip()),
                        min_noise_strength=args.in_play_min_noise_strength, min_vwap_ext_pct=args.in_play_min_vwap_ext,
                        max_vwap_ext_pct=args.in_play_max_vwap_ext, min_trend_gap_pct=args.in_play_min_trend_gap,
                        max_change_pct=args.in_play_max_change,
                        max_market_day_return_pct=args.in_play_max_market_day_return,
                        min_day_return_pct=args.in_play_min_day_return, max_day_return_pct=args.in_play_max_day_return,
                        min_range_pos=args.in_play_min_range_pos, min_close_vwap_pct=args.in_play_min_close_vwap)


def _cmd_backtest(args) -> None:
    from app.research.backtest import run_backtest
    from app.research.store import save_backtest
    from app.strategies import build_strategy

    bars, end = _load(args)
    strategy = build_strategy(args.strategy, **_parse_pairs(args.param, multi=False))
    risk = _risk(args)
    result = run_backtest(bars, strategy, risk, in_play=_in_play(args))
    print(f"{strategy.key} v{strategy.version} {strategy.params}")
    _print_metrics(result.metrics)
    if args.save:
        bid = save_backtest(result, args.start, end, risk.capital,
                            extra={"symbols": sorted(set(bars["symbol"])), "timeframe": args.timeframe,
                                   "allow_shorts": args.allow_shorts, "risk": risk.__dict__ | {
                                       "no_new_entries_after": str(risk.no_new_entries_after),
                                       "exit_warning_at": str(risk.exit_warning_at),
                                       "force_exit_by": str(risk.force_exit_by)}})
        print(f"Saved backtest {bid}")


def _cmd_walk_forward(args) -> None:
    from app.research.walkforward import walk_forward

    bars, _ = _load(args)
    wf = walk_forward(bars, args.strategy, _parse_pairs(args.grid, multi=True), args.train, args.test,
                      risk=_risk(args), min_trades=args.min_trades, in_play=_in_play(args))
    for f in wf.folds:
        print(f"train {f.train[0]}..{f.train[1]}  test {f.test[0]}..{f.test[1]}  params {f.params}  "
              f"train_net {f.train_metrics['net_pnl']}  test_net {f.test_metrics['net_pnl']} "
              f"({f.test_metrics['trades']} trades)")
    print("Out-of-sample:")
    _print_metrics(wf.oos_metrics)


def _cmd_short_eligible(args) -> None:
    from app.db import connect

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    with connect() as conn:
        updated = conn.execute(
            """
            UPDATE instruments SET intraday_short_eligible = %s, eligibility_checked_at = now(), updated_at = now()
            WHERE exchange = 'NSE' AND tradingsymbol = ANY(%s) RETURNING tradingsymbol
            """,
            (not args.revoke, symbols),
        ).fetchall()
    found = {r["tradingsymbol"] for r in updated}
    print(f"{'Revoked' if args.revoke else 'Marked'} intraday short eligibility: {', '.join(sorted(found)) or 'none'}")
    if set(symbols) - found:
        print(f"Unknown symbols: {', '.join(sorted(set(symbols) - found))}", file=sys.stderr)
        sys.exit(1)


def main(argv: list[str] | None = None) -> None:
    from app.kite.historical import TIMEFRAMES

    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="apply pending SQL migrations").set_defaults(func=_cmd_migrate)
    sub.add_parser("session", help="show the current Kite session").set_defaults(func=_cmd_session)
    sub.add_parser("sync-instruments", help="refresh the NSE equity master").set_defaults(func=_cmd_sync_instruments)
    bp = sub.add_parser("build-pool", help="rebuild the daily stock pool (liquid stocks on Zerodha's MIS list)")
    bp.add_argument("--date", type=date.fromisoformat, help="pool date; defaults to today")
    bp.set_defaults(func=_cmd_build_pool)
    se = sub.add_parser("short-eligible", help="mark symbols as intraday-shortable (from Zerodha's MIS list)")
    se.add_argument("--symbols", required=True)
    se.add_argument("--revoke", action="store_true")
    se.set_defaults(func=_cmd_short_eligible)
    bf = sub.add_parser("backfill", help="download historical candles")
    bf.add_argument("--symbols", required=True, help='comma-separated NSE symbols, or "pool"')
    bf.add_argument("--timeframe", choices=sorted(TIMEFRAMES), default="5m")
    bf.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    bf.add_argument("--to", type=date.fromisoformat, help="inclusive; defaults to today")
    bf.set_defaults(func=_cmd_backfill)

    def research_args(p):
        p.add_argument("--strategy", required=True)
        p.add_argument("--symbols", required=True,
                       help='comma-separated NSE symbols, or "pool" (stocks on the MIS list, latest pool)')
        p.add_argument("--timeframe", choices=sorted(TIMEFRAMES), default="5m")
        p.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
        p.add_argument("--to", type=date.fromisoformat, help="inclusive; defaults to today")
        p.add_argument("--allow-shorts", action="store_true",
                       help="research only: assumes every symbol is shortable intraday")
        p.add_argument("--max-trades", type=int, help="override MAX_TRADES_PER_DAY")
        p.add_argument("--max-open", type=int, help="override MAX_OPEN_POSITIONS")
        p.add_argument("--risk-per-trade", type=float, help="override RISK_PER_TRADE_INR")
        p.add_argument("--in-play-top", type=int, default=0, help="trade only the day's top N stocks in play")
        p.add_argument("--in-play-bar", type=int, default=1, help="select after this many bars have closed")
        p.add_argument("--in-play-min-rvol", type=float, default=1.5)
        p.add_argument("--in-play-min-gap", type=float, default=0.0, help="minimum |gap| in percent")
        p.add_argument("--in-play-rank", choices=["rvol", "gap", "rvol_x_gap", "drift", "noise"], default="rvol")
        p.add_argument("--in-play-max-drift", type=float, help="only stocks with recent intraday drift <= this %%")
        p.add_argument("--in-play-min-signed-gap", type=float, help="skip stocks that gapped below this %%")
        p.add_argument("--in-play-max-market-gap", type=float,
                       help="skip days when the market opened above this gap %% (0 = only when it opened down)")
        p.add_argument("--market-symbol", help='market index for --in-play-max-market-gap, e.g. "NIFTY 50"')
        p.add_argument("--in-play-min-turnover", type=float, help="skip stocks trading less than this (₹ crore/day)")
        p.add_argument("--in-play-min-price", type=float, help="skip stocks whose previous close is below this (₹)")
        p.add_argument("--in-play-max-price", type=float, help="skip stocks whose previous close is above this (₹)")
        p.add_argument("--in-play-min-sessions", type=int, help="skip stocks with fewer sessions of history")
        p.add_argument("--in-play-exclude", default="", help="comma-separated symbols the screener never picks")
        p.add_argument("--in-play-min-noise-strength", type=float,
                       help="rank noise: skip breakouts less than this many sigmas beyond their band")
        p.add_argument("--in-play-min-vwap-ext", type=float,
                       help="rank noise: skip breakouts closing less than this %% beyond VWAP")
        p.add_argument("--in-play-max-vwap-ext", type=float, help="skip stocks closing above this %% from VWAP")
        p.add_argument("--in-play-min-day-return", type=float, help="skip stocks below this %% from the day's open")
        p.add_argument("--in-play-max-day-return", type=float, help="skip stocks above this %% from the day's open")
        p.add_argument("--in-play-min-range-pos", type=float,
                       help="skip stocks below this position in the day's range (0 = low, 1 = high)")
        p.add_argument("--in-play-min-close-vwap", type=float, help="skip stocks not more than this %% above VWAP")
        p.add_argument("--in-play-max-market-day-return", type=float,
                       help="skip days when --market-symbol is above this %% from its open at the selection bar")
        p.add_argument("--in-play-max-change", type=float,
                       help="skip stocks closing more than this %% above the previous close")
        p.add_argument("--in-play-min-trend-gap", type=float,
                       help="rank noise: skip breakouts whose open gapped no more than this %% their way")

    bt = sub.add_parser("backtest", help="backtest one strategy configuration")
    research_args(bt)
    bt.add_argument("--param", action="append", help="strategy parameter, e.g. target_r=1.5")
    bt.add_argument("--save", action="store_true", help="store results in the backtests tables")
    bt.set_defaults(func=_cmd_backtest)

    wf = sub.add_parser("walk-forward", help="walk-forward parameter search with out-of-sample results")
    research_args(wf)
    wf.add_argument("--grid", action="append", help="parameter values, e.g. target_r=1.5,2,3")
    wf.add_argument("--train", type=int, default=40, help="training sessions per fold")
    wf.add_argument("--test", type=int, default=20, help="test sessions per fold")
    wf.add_argument("--min-trades", type=int, default=10, help="minimum training trades to accept parameters")
    wf.set_defaults(func=_cmd_walk_forward)

    args = parser.parse_args(argv)
    logging.basicConfig(level=settings.log_level)
    args.func(args)


if __name__ == "__main__":
    main()
