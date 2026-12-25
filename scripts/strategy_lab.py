"""Offline portfolio experiments. Run from the repo root with scripts/backend-env.sh."""
import json
import argparse
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

import historical_flow as flow
from app.research.backtest import _Engine
from app.research.costs import CostModel
from app.strategies import build_strategy

OUT = Path("reports/experiments")

# These post-ranking settings were absent when the 669-trade reference was saved.
PROFILE_OPTIONS = {
    "drift_short": "max_signal_rise_pct",
    "noise_breakout": "max_range3_pct",
    "momentum_long": "limit_at_close",
}


def original_traders():
    for cfg, strategy, flt, risk in flow.strategies():
        option = PROFILE_OPTIONS.get(strategy.key)
        if option:
            params = json.loads(cfg.trading_strategy_params)
            params.pop(option, None)
            cfg = cfg.model_copy(update={"trading_strategy_params": json.dumps(params)})
            strategy = build_strategy(strategy.key, **params)
        yield cfg, strategy, flt, risk


def cache():
    """Keep all original top picks including those blocked by another trade."""
    counts, traders, picks, frames, recorded, leverage, _ = flow.selected_sessions()
    data = []
    for cfg, strategy, flt, risk in traders:
        for day, (symbol,) in picks[strategy.key].items():
            if counts.loc[str(day)].max() < 72:
                continue
            f = frames[symbol, day]
            if f.ts.iloc[-1] + timedelta(minutes=5) < pd.Timestamp.combine(day, risk.force_exit_by).tz_localize("Asia/Kolkata"):
                raise ValueError(f"Incomplete pick: {day} {symbol}")
            data.append(f.assign(key=strategy.key, lev=recorded.get((day, symbol), leverage.get(symbol, 1))))
    pd.concat(data, ignore_index=True).to_csv(OUT / "picks.csv.gz", index=False)
    print(len(data), "candidate sessions", flush=True)


class Trial:
    """Overlay one causal rule. Only the original top pick may signal."""
    def __init__(self, strategy, rule):
        self.base = strategy
        self.rule = rule

    def on_bar(self, bar, state):
        signal = self.base.on_bar(bar, state)
        if signal is None:
            return None
        side = 1 if signal.side == 'long' else -1
        if self.rule == "avoid_exhaustion" and side * (bar.close / bar.open - 1) > .01:
            return None
        if self.rule == "avoid_reversal" and side * (bar.close / bar.open - 1) < -.003:
            return None
        if self.rule == "avoid_wide" and (bar.high - bar.low) / bar.close > .02:
            return None
        if self.rule == "avoid_volatile" and bar.range3_pct > 5:
            return None
        if self.rule.startswith("limit"):
            return replace(signal, limit_price=bar.close * (1 - side * float(self.rule[5:]) / 10000))
        if self.rule == "one_r":
            return replace(signal, target_r=1.)
        if self.rule == "stop_cap":
            stop = bar.close * (1 - side * .0125)
            return replace(signal, stop=stop if side * (stop - signal.stop) > 0 else signal.stop)
        return signal

    def manage(self, bar, position, state):
        from app.strategies.base import EXIT
        original = self.base.manage(bar, position, state)
        if original == EXIT:
            return EXIT
        side = 1 if position.side == 'long' else -1
        gain = side * (bar.close / position.entry_price - 1)
        if self.rule == "stalled" and position.bars_held == 6 and gain < 0:
            return EXIT
        if self.rule == "failed" and position.bars_held <= 6 and gain < -.005:
            return EXIT
        if self.rule == "time_stop" and position.bars_held == 12 and gain < .002:
            return EXIT
        locks = {"early_lock": (.006, .002), "half_lock": (.01, .005),
                 "trail": (.015, gain * .6), "risk_lock": (.5 * position.risk_per_share / position.entry_price, .003)}
        if self.rule in locks:
            trigger, keep = locks[self.rule]
            if gain >= trigger:
                stop = position.entry_price * (1 + side * keep)
                if original is None or side * (stop - original) > 0:
                    return stop
        return original


class StrictEngine(_Engine):
    """Require price to trade through a limit by 1 bp. No opening-price improvement."""
    def _try_enter(self, bar, sig, reference=None):
        limit = sig.limit_price
        if limit is not None:
            if (bar.low > limit * .9999 if sig.side == "long" else bar.high < limit * 1.0001):
                return
            bar = bar._replace(open=limit)
        super()._try_enter(bar, sig, reference)


class Lab:
    def __init__(self, *, original=False):
        self.traders = list(original_traders() if original else flow.strategies())
        self.keys = [s.key for _, s, _, _ in self.traders]
        f = pd.read_csv(OUT / "picks.csv.gz", float_precision="round_trip", keep_default_na=False, na_values=[""])
        f.ts = pd.to_datetime(f.ts, utc=True).dt.tz_convert("Asia/Kolkata")
        f.session_date = pd.to_datetime(f.session_date).dt.date
        self.bars = {(d, k): list(g.itertuples(index=False)) for (d, k), g in f.groupby(["session_date", "key"])}
        self.results = {}
        daily = pd.read_csv(flow.OUT / "daily.csv")
        self.days = [date.fromisoformat(d) for d in daily.loc[
            ~daily.status.isin(["truncated session", "warm-up"]), "session"]]

    def run(self, rules, bps=3, year=None, fixed=False, strict=False):
        overrides = {s.key: build_strategy(s.key, **{**s.params, **rules[s.key]})
                     for _, s, _, _ in self.traders if isinstance(rules.get(s.key), dict)}
        trades = []
        pnl = 0
        cfg0 = self.traders[0][0]
        costs = CostModel(slippage_bps=bps)
        for d in self.days:
            if year and d.year != year:
                continue
            scale = 1.
            compound = not fixed and cfg0.trading_compound_since and d >= cfg0.trading_compound_since
            if compound:
                scale = max(0, cfg0.trading_account_capital_inr + pnl) / (
                    cfg0.trading_account_sized_for_inr or cfg0.trading_account_capital_inr)
            entered = set()
            for cfg, strategy, flt, risk in self.traders:
                key = strategy.key
                rows = self.bars.get((d, key))
                pools = flow.idle_pools(cfg, entered)
                if not rows or not pools or not scale:
                    continue
                rule = rules.get(key, "base")
                k = (d, key, pools, scale, json.dumps(rule, sort_keys=True), bps, strict)
                if k not in self.results:
                    mult = pools * scale
                    if rule == "vol_budget":
                        mult *= min(1, 4 / max(.01, rows[0].range3_pct))
                    sizing = replace(risk, capital=risk.capital * mult, risk_per_trade=risk.risk_per_trade * mult,
                                     leverage=min(risk.leverage, rows[0].lev))
                    active = overrides.get(key) or Trial(strategy, rule)
                    engine = (StrictEngine if strict else _Engine)(active, sizing, costs, flt.select_bar - 1)
                    for bar in rows:
                        engine.step(bar.ts, [bar])
                    engine.finish()
                    assert len(engine.closed) <= 1
                    self.results[k] = engine.closed[0] if engine.closed else None
                trade = self.results[k]
                if trade:
                    trades.append(dict(strategy=key, pools=pools, **vars(trade)))
                    entered.add(key)
                    if compound:
                        pnl += trade.net_pnl
        return pd.DataFrame(trades)


def stats(t):
    net = t.net_pnl
    daily = t.groupby("session_date").net_pnl.sum()
    equity = np.r_[0, daily.cumsum()]
    return dict(trades=len(t), win_pct=100*(net > 0).mean(), profit=net.clip(lower=0).sum(),
                loss=-net.clip(upper=0).sum(), net=net.sum(),
                drawdown=(np.maximum.accumulate(equity)-equity).max(), worst_day=daily.min())


def train(lab):
    menu = ["base", "avoid_exhaustion", "avoid_reversal", "avoid_wide", "avoid_volatile",
            "one_r", "stop_cap", "failed", "stalled", "time_stop", "early_lock", "half_lock",
            "trail", "risk_lock", "vol_budget"]
    records = []
    for key in lab.keys:
        rules = menu + (["limit0", "limit10"] if key in ("momentum_long", "noise_breakout") else [])
        for rule in rules:
            t = lab.run({key: rule}, year=2025)
            own = t[t.strategy == key]
            records.append(dict(strategy=key, rule=rule, **stats(own),
                                portfolio=t.net_pnl.sum(), portfolio_loss=-t.net_pnl.clip(upper=0).sum(),
                                h1=t[t.session_date < date(2025,7,1)].net_pnl.sum(),
                                h2=t[t.session_date >= date(2025,7,1)].net_pnl.sum()))
    table = pd.DataFrame(records)
    table.to_csv(OUT / "training.csv", index=False, float_format="%.2f")
    for key, group in table.groupby("strategy"):
        base = group.iloc[0]
        print(key, group[(group.rule == "base") | ((group.net > base.net) & (group.loss < base.loss))].round(1).to_string(index=False))


def verify(lab, path=OUT / "baseline_trades.csv"):
    reference = pd.read_csv(path)
    base = lab.run({})
    for col in ("strategy", "symbol", "session_date", "side", "exit_reason", "qty", "pools", "entry_time", "exit_time"):
        assert base[col].astype(str).equals(reference[col].astype(str)), col
    for col in ("entry_price", "exit_price", "fees", "net_pnl"):
        np.testing.assert_allclose(base[col], reference[col], rtol=0, atol=1e-6)
    print("Verified", path, stats(base))


def compare(lab, rules):
    records, months = [], []
    profiles = {"baseline": {}, "initial": rules}
    for name in ("paper", "lower_losses"):
        profiles[name] = json.loads((OUT / f"{name}.json").read_text())
    profiles["drift_only"] = {"drift_short": profiles["paper"]["drift_short"]}
    for scenario, bps in (("configured", 3), ("double_slippage", 6), ("high_slippage", 10),
                          ("fixed", 3), ("strict", 3)):
        for name, plan in profiles.items():
            t = lab.run(plan, bps=bps, fixed=scenario == "fixed", strict=scenario == "strict")
            assert t.groupby("session_date").pools.sum().max() <= 2
            if scenario == "configured":
                if name in ("initial", "paper", "lower_losses"):
                    t.to_csv(OUT / f"{name}_trades.csv", index=False)
                for period, part in t.groupby(t.session_date.astype(str).str[:7]):
                    months.append(dict(period=period, version=name, **stats(part)))
            for period in ("2025", "2026", "both"):
                part = t if period == "both" else t[t.session_date.astype(str).str[:4] == period]
                for key in ["portfolio", *lab.keys]:
                    group = part if key == "portfolio" else part[part.strategy == key]
                    records.append(dict(scenario=scenario, period=period, version=name, strategy=key, **stats(group)))
    df = pd.DataFrame(records)
    df.to_csv(OUT / "comparison.csv", index=False, float_format="%.2f")
    pd.DataFrame(months).to_csv(OUT / "monthly.csv", index=False, float_format="%.2f")
    print(df[(df.strategy == "portfolio") & (df.scenario == "configured")].round(2).to_string(index=False))


def sensitivity(lab):
    """Paired comparisons. The bootstrap resamples whole months, preserving within-month dependence."""
    import yaml

    paper = json.loads((OUT / "paper.json").read_text())
    daily = pd.DataFrame(index=lab.days)
    records = []
    for name in ("baseline", "paper", "lower_losses"):
        plan = {} if name == "baseline" else json.loads((OUT / f"{name}.json").read_text())
        t = lab.run(plan)
        daily[name] = t.groupby("session_date").net_pnl.sum().reindex(lab.days, fill_value=0)
        if name == "baseline":
            continue
        changes = daily[name] - daily.baseline
        daily[name + "_delta"] = changes
        months = changes.groupby([d.strftime("%Y-%m") for d in lab.days]).sum()
        samples = np.random.default_rng(42).choice(months.values, (20000, len(months))).sum(axis=1)
        records.append(dict(profile=name, delta=changes.sum(), positive_months=(months > 0).sum(),
                            months=len(months), without_best_three=changes.sum()-changes.nlargest(3).sum(),
                            bootstrap_low=np.percentile(samples, 2.5), bootstrap_high=np.percentile(samples, 97.5)))
        services = {}
        for cfg, s, _, _ in lab.traders:
            if s.key in PROFILE_OPTIONS:
                params = {**json.loads(cfg.trading_strategy_params), **plan.get(s.key, {})}
                service = {"drift_short": "trader", "momentum_long": "trader-momentum",
                           "noise_breakout": "trader-noise"}[s.key]
                services[service] = {"environment": {"TRADING_STRATEGY_PARAMS": json.dumps(params)}}
        (OUT / f"{name}.compose.yaml").write_text(yaml.safe_dump({"services": services}))
    daily.to_csv(OUT / "daily.csv", index_label="session", float_format="%.2f")
    pd.DataFrame(records).to_csv(OUT / "robustness.csv", index=False, float_format="%.2f")
    rows = []
    for cap in (.2, .25, .3, .35, .4):
        for strict in (False, True):
            config = {**paper, "drift_short": {"max_signal_rise_pct": cap}}
            t = lab.run(config, strict=strict)
            rows.append(dict(cap=cap, strict=strict, **stats(t)))
    pd.DataFrame(rows).to_csv(OUT / "thresholds.csv", index=False, float_format="%.2f")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("steps", nargs="+", choices=["cache", "verify", "train", "compare"])
    steps = parser.parse_args().steps
    OUT.mkdir(exist_ok=True, parents=True)
    if "cache" in steps:
        cache()
    if set(steps) - {"cache"}:
        lab = Lab(original=True)
        verify(lab)
        if "verify" in steps:
            verify(Lab(), OUT / "lower_losses_trades.csv")
        if "train" in steps:
            train(lab)
        if "compare" in steps:
            compare(lab, json.loads((OUT / "plan.json").read_text()))
            sensitivity(lab)
