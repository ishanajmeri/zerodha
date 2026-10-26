"""Intraday breakdown scanner (short side): liquid universe -> bearish score -> 5m opening-range
breakdown -> stop, target and position size.

Every 5m candle close from 09:30, each stock gets a bearish score out of 100:
  vwap_prev_close   25  12.5 each for closing below today's VWAP and below the previous close
  breakdown         25  25 for a 5m close below the opening-range (first 15 minutes) low,
                        10 if it only traded below it
  rvol              20  volume so far vs normal for that time of day: 0 at 1x, full at 3x
  sector_market     15  7.5 for the market (Nifty 50) down from its previous close (full at -0.5%),
                        7.5 for the stock's industry peers down on average (full at -1%)
  spread_liquidity  15  7.5 for the bid/ask spread (full at <= 0.05%, 0 at 0.20%; unknown = 3.75),
                        7.5 for 20-day turnover (0 at ₹30 crore, full at ₹300 crore)
A stock is a hit when its score is at least `min_score` (70), it closed below the opening-range low,
and selling there pays at least `min_reward_risk` x the risk after charges and slippage, with the stop
just above the candle's high and the target at the nearest support (previous day's low, else a
measured move of one opening range). The point scales are a first model, to be tested on history.

The first possible breakdown is the 09:30-09:35 candle: a candle inside the range can't close below
its low. The 09:30 scan still scores everything else.
"""

import math
from dataclasses import dataclass
from datetime import timedelta

import numpy as np
import pandas as pd

from app.config import settings
from app.research.costs import CostModel

WEIGHTS = {"vwap_prev_close": 25, "breakdown": 25, "rvol": 20, "sector_market": 15, "spread_liquidity": 15}


@dataclass(frozen=True)
class ScanRules:
    timeframe_minutes: int = 5
    opening_range_minutes: int = 15
    min_score: float = 70.0
    max_spread_pct: float = 0.10  # reported as spread_ok; the score itself scales from 0.05% to 0.20%
    min_reward_risk: float = 1.5
    stop_buffer_pct: float = 0.05  # stop this far above the breakdown candle's high
    risk_per_trade: float = 100.0  # sizes the trade, so fixed charges are weighed correctly
    min_rvol: float = 1.5  # reported as the rvol check; the score itself scales from 1x to 3x

    @classmethod
    def from_settings(cls) -> "ScanRules":
        return cls(opening_range_minutes=settings.scanner_opening_range_minutes, min_score=settings.scanner_min_score,
                   min_rvol=settings.scanner_min_rvol, max_spread_pct=settings.scanner_max_spread_pct,
                   min_reward_risk=settings.scanner_min_reward_risk, risk_per_trade=settings.risk_per_trade_inr)

    @property
    def or_bars(self) -> int:
        return self.opening_range_minutes // self.timeframe_minutes


def reward_risk(entry: float, stop: float, target: float, costs: CostModel, risk_inr: float) -> float | None:
    """Net reward / net risk of a short at `entry`; None when the levels don't make a short."""
    if not stop > entry > target:
        return None
    e, s, t = costs.slipped("sell", entry), costs.slipped("buy", stop), costs.slipped("buy", target)
    if not s > e > t:
        return None
    qty = max(int(risk_inr // (s - e)), 1)
    entry_fee = costs.order_charges("sell", e, qty)
    reward = (e - t) * qty - entry_fee - costs.order_charges("buy", t, qty)
    risk = (s - e) * qty + entry_fee + costs.order_charges("buy", s, qty)
    return reward / risk


def evaluate(frame: pd.DataFrame, rules: ScanRules, costs: CostModel | None = None,
             spreads: dict[str, float] | None = None) -> pd.DataFrame:
    """Per-stock facts and rule checks for every bar of `frame` (one symbol; needs bar_index, vwap,
    rvol, prev_close, prev_low, turnover_cr) that closes once the opening range is complete.
    One row per scanned bar, scan_at = the bar's close. Scoring needs the cross-section: see score()."""
    costs = costs or CostModel()
    sd, idx = frame["session_date"], frame["bar_index"]
    n = rules.or_bars
    in_range = idx < n
    or_high = frame["high"].where(in_range).groupby(sd).transform("max")
    or_low = frame["low"].where(in_range).groupby(sd).transform("min")
    # Known once the range's last bar has closed; the range bars themselves can't break it.
    after = idx >= n
    prev_bar_close = frame["close"].groupby(sd).shift()

    out = pd.DataFrame({
        "symbol": frame["symbol"], "session_date": sd,
        "scan_at": pd.to_datetime(frame["ts"]) + timedelta(minutes=rules.timeframe_minutes),
        "price": frame["close"], "prev_close": frame["prev_close"], "vwap": frame["vwap"], "rvol": frame["rvol"],
        "or_high": or_high, "or_low": or_low, "turnover_cr": frame["turnover_cr"],
    })[idx >= n - 1]
    rows = frame.loc[out.index]
    out["chg_pct"] = (rows["close"] / rows["prev_close"] - 1) * 100
    checks = pd.DataFrame(index=out.index)
    checks["below_prev_close"] = rows["close"] < rows["prev_close"]
    checks["below_vwap"] = rows["close"] < rows["vwap"]
    checks["rvol"] = rows["rvol"] >= rules.min_rvol
    checks["broke_or_low"] = after[out.index] & (rows["low"] < out["or_low"])
    checks["closed_below_support"] = after[out.index] & (rows["close"] < out["or_low"])
    out["fresh"] = checks["closed_below_support"] & ~(prev_bar_close[out.index] < out["or_low"])

    out["stop"] = rows["high"] * (1 + rules.stop_buffer_pct / 100)
    measured = rows["close"] - (out["or_high"] - out["or_low"])
    out["target"] = rows["prev_low"].where(rows["prev_low"] < rows["close"], measured)
    rr = [reward_risk(e, s, t, costs, rules.risk_per_trade) if ok else None
          for e, s, t, ok in zip(out["price"], out["stop"], out["target"], checks["closed_below_support"])]
    out["reward_risk"] = pd.Series(rr, index=out.index, dtype="float64")
    checks["reward_risk"] = out["reward_risk"] >= rules.min_reward_risk

    out["spread_pct"] = out["symbol"].map(spreads or {}).astype("float64")
    checks["spread_ok"] = out["spread_pct"] <= rules.max_spread_pct
    for col in checks:
        out[f"ok_{col}"] = checks[col].astype(bool)
    return out.reset_index(drop=True)


def sector_moves(results: pd.DataFrame, industries: dict[str, str]) -> pd.Series:
    """Average % change from the previous close of each industry's stocks, per scan
    (index: scan_at, industry). Each stock's move is clipped to ±5% so one outlier can't dominate;
    industries with fewer than 3 stocks in the scan get no reading."""
    df = pd.DataFrame({"scan_at": results["scan_at"], "industry": results["symbol"].map(industries),
                       "chg": results["chg_pct"].clip(-5, 5)}).dropna()
    g = df.groupby(["scan_at", "industry"])["chg"].agg(["sum", "count"])
    return (g["sum"] / g["count"]).where(g["count"] >= 3).dropna()


def _ramp(x: pd.Series, zero: float, full: float) -> pd.Series:
    """0 at `zero`, 1 at `full` (either direction), clipped; NaN -> 0."""
    return ((x - zero) / (full - zero)).clip(0, 1).fillna(0)


def score(results: pd.DataFrame, rules: ScanRules, market_chg: pd.Series | dict | None = None,
          industries: dict[str, str] | None = None, sector_chg: pd.Series | None = None) -> pd.DataFrame:
    """Add the bearish score, the hit decision and the position size. `market_chg`: market % change
    from its previous close by scan_at. `sector_chg`: from sector_moves(); by default computed from
    `results` itself (the live scan's cross-section)."""
    from app.trading.risk import RiskConfig, position_size

    industries = industries or {}
    out = results.copy()
    out["industry"] = out["symbol"].map(industries)
    if sector_chg is None:
        sector_chg = sector_moves(out, industries)
    key = pd.MultiIndex.from_arrays([out["scan_at"], out["industry"]])
    out["sector_chg_pct"] = pd.Series(sector_chg.reindex(key).to_numpy(), index=out.index) if len(sector_chg) \
        else np.nan
    out["market_chg_pct"] = out["scan_at"].map(market_chg if market_chg is not None else {}).astype("float64")

    pts = pd.DataFrame(index=out.index)
    pts["vwap_prev_close"] = 12.5 * out["ok_below_vwap"] + 12.5 * out["ok_below_prev_close"]
    pts["breakdown"] = np.where(out["ok_closed_below_support"], 25.0, np.where(out["ok_broke_or_low"], 10.0, 0.0))
    pts["rvol"] = 20 * _ramp(out["rvol"], 1.0, 3.0)
    pts["sector_market"] = 7.5 * _ramp(out["market_chg_pct"], 0.0, -0.5) + 7.5 * _ramp(out["sector_chg_pct"], 0.0, -1.0)
    spread_pts = 7.5 * _ramp(out["spread_pct"], 0.20, 0.05)
    liquidity_pts = 7.5 * _ramp(np.log(out["turnover_cr"].clip(lower=1)), math.log(30), math.log(300))
    pts["spread_liquidity"] = spread_pts.where(out["spread_pct"].notna(), 3.75) + liquidity_pts
    pts = pts.round(1)
    out["score"] = pts.sum(axis=1).round(1)
    out["points"] = pts.to_dict("records")
    out["ok_score"] = out["score"] >= rules.min_score
    out["passed"] = out["ok_score"] & out["ok_closed_below_support"] & out["ok_reward_risk"]

    risk = RiskConfig.from_settings(allow_shorts=True, risk_per_trade=rules.risk_per_trade)
    out["qty"] = [position_size(risk, "short", p, s, 0.0)[0] if ok else None
                  for p, s, ok in zip(out["price"], out["stop"], out["ok_closed_below_support"])]
    out["checks"] = [_checks(r) for r in out.to_dict("records")]
    return out


def _checks(r: dict) -> dict:
    c = {k[3:]: bool(r[k]) for k in r if k.startswith("ok_")}
    if pd.isna(r["spread_pct"]):
        c["spread_ok"] = None  # no live quote: unknown, not failed
    return c


def rank(results: pd.DataFrame) -> pd.DataFrame:
    """Hits first, then by score, fresh breakdowns before older ones, then reward/risk."""
    return results.sort_values(["passed", "score", "fresh", "reward_risk"], ascending=False,
                               na_position="last").reset_index(drop=True)
