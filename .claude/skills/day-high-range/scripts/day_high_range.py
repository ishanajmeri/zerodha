#!/usr/bin/env python3
"""Estimate the likely range for today's day HIGH of one NSE stock.

Input: ~1 year of 5-minute candles (CSV), the current price, and optionally the
current time and today's candles so far. Method:

  1. For every past day, measure how far price rose AFTER the same time of day
     ("up-move" = max high after time t / price at t - 1).
  2. Divide each up-move by that day's volatility, so calm and wild days can be
     compared. Volatility = 14-day avg range^0.2 x that morning's range^0.8
     (the 14-day range alone badly under-shot big-morning-move days).
  3. Multiply the percentiles of that ratio by TODAY's volatility and apply them
     to the current price. The high can't be below today's high so far.
  4. Optionally repeat using only past days whose opening gap was close to
     today's gap.
  5. Walk-forward check: for the last N days, predict each one using only the
     days before it, and count how often the real high stayed under each band.

Output is a statistical range, not a forecast of news.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import pandas as pd

# The maths lives in the backend so the dashboard can show it too.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "../../../../backend"))
from app.research.day_range import CLOSE_MIN, OPEN_MIN, PCTS, estimate, estimate_low  # noqa: E402


def load_candles(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    ts_col = next((c for c in ("datetime", "timestamp", "date", "time") if c in df.columns), None)
    if ts_col is None:
        sys.exit(f"No date/time column found. Columns: {list(df.columns)}")
    if ts_col == "date" and "time" in df.columns:
        ts = pd.to_datetime(df["date"].astype(str) + " " + df["time"].astype(str))
    else:
        ts = pd.to_datetime(df[ts_col])
    if getattr(ts.dt, "tz", None) is not None:
        ts = ts.dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    for c in ("open", "high", "low", "close"):
        if c not in df.columns:
            sys.exit(f"Missing column '{c}'. Columns: {list(df.columns)}")
    out = pd.DataFrame({
        "ts": ts,
        "open": df["open"].astype(float),
        "high": df["high"].astype(float),
        "low": df["low"].astype(float),
        "close": df["close"].astype(float),
    }).dropna().sort_values("ts").drop_duplicates("ts")
    out["day"] = out["ts"].dt.date
    out["minute"] = out["ts"].dt.hour * 60 + out["ts"].dt.minute
    out = out[(out["minute"] >= OPEN_MIN) & (out["minute"] < CLOSE_MIN)]
    return out.reset_index(drop=True)


def parse_hhmm(s: str | None) -> int | None:
    if not s:
        return None
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True, help="5-minute candles, ~1 year")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--price", type=float, required=True, help="current price")
    ap.add_argument("--time", help="current time HH:MM (IST). Omit = at/before the open")
    ap.add_argument("--today-csv", help="today's 5-min candles so far, if not inside --csv")
    ap.add_argument("--open", type=float, help="today's open (if no today candles)")
    ap.add_argument("--high-so-far", type=float, help="today's high so far (if no today candles)")
    ap.add_argument("--prev-close", type=float, help="yesterday's close (default: last day in --csv)")
    ap.add_argument("--upper-band", type=float, help="today's upper circuit price, caps the range")
    ap.add_argument("--today", help="today's date YYYY-MM-DD (default: day after last full day)")
    ap.add_argument("--check-days", type=int, default=60, help="walk-forward check length")
    ap.add_argument("--mode", default="w0.8",
                    help="volatility unit: wX = 14-day range^(1-X) * today's morning range^X. "
                         "w0.8 tested best (momentum + normal days); atr = old 14-day-only")
    ap.add_argument("--side", default="high", choices=["high", "low"],
                    help="high = how far up today (longs); low = how far down (shorts)")
    ap.add_argument("--low-so-far", type=float, help="today's low so far (with --side low, if no today candles)")
    ap.add_argument("--lower-band", type=float, help="today's lower circuit price (with --side low)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    c = load_candles(a.csv)
    if a.today_csv:
        c = pd.concat([c, load_candles(a.today_csv)]).drop_duplicates("ts").sort_values("ts")

    cutoff = parse_hhmm(a.time) or OPEN_MIN
    today = pd.to_datetime(a.today).date() if a.today else None
    last_day = c["day"].max()
    if today is None:
        # if the last day in the file is incomplete (< 70 candles) treat it as today
        today = last_day if (c["day"] == last_day).sum() < 70 else None

    today_c = c[c["day"] == today] if today is not None else c.iloc[0:0]
    hist = c[c["day"] != today] if today is not None else c
    hist_days = sorted(hist["day"].unique())
    if len(hist_days) < 60:
        sys.exit(f"Only {len(hist_days)} past days in the data; need at least 60.")

    common = dict(symbol=a.symbol, time_label=a.time or "open", prev_close_in=a.prev_close, open_in=a.open,
                  check_days=a.check_days, mode=a.mode)
    if a.side == "low":
        res = estimate_low(hist, today_c, a.price, cutoff, lso_in=a.low_so_far, lower_band=a.lower_band, **common)
    else:
        res = estimate(hist, today_c, a.price, cutoff, hsf_in=a.high_so_far, upper_band=a.upper_band, **common)
    gap = res["gap_pct"]
    H = "low" if a.side == "low" else "high"

    if a.json:
        print(json.dumps(res, indent=2, default=str))
        return

    print(f"{a.symbol}  price {a.price}  time {res['time']}  prev close {res['prev_close']}"
          + (f"  gap {res['gap_pct']:+.2f}%" if gap is not None else ""))
    print(f"{H} so far {res['high_so_far']}  14-day avg range {res['atr14_pct']}%  past days used {res['days_used']}")
    print(f"\nChance of a NEW {H} {'below' if H == 'low' else 'above'} {res['high_so_far']} later today: {res['new_high_prob']}%")
    if "if_new_high" in res:
        print(f"  if it breaks out, the {H} reaches about: "
              + "  ".join(f"{p}={v} ({(v / a.price - 1) * 100:+.2f}%)" for p, v in res["if_new_high"].items()))
    print(f"\nDay-{H} range (all past days; P25 = nearest, P95 = furthest):")
    for p, v in res["range_all_days"].items():
        print(f"  {p}: {v:>10}  ({(v / a.price - 1) * 100:+.2f}%)")
    if "range_similar_gap" in res:
        lo, hi = res["similar_gap_span_pct"]
        print(f"\nDay-{H} range (60 days with gap {lo:+.2f}% .. {hi:+.2f}%):")
        for p, v in res["range_similar_gap"].items():
            print(f"  {p}: {v:>10}  ({(v / a.price - 1) * 100:+.2f}%)")
    print(f"\nChance the {H} gets at least this far from the current price:")
    for k, v in res["touch_prob"].items():
        print(f"  {k:>6}: {v}%")
    if "check" in res:
        ch = res["check"]
        print(f"\nCheck on last {ch['days']} days (should be close to 25/50/75/90/95):")
        print(f"  real {H} no further than " + "  ".join(f"{p}={ch[p]}%" for p in [f'P{x}' for x in PCTS]))
        print(f"  new {H} after this time: predicted {ch['new_high_predicted']}% of days, "
              f"actual {ch['new_high_actual']}%")


if __name__ == "__main__":
    main()
