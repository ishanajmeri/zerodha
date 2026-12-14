---
name: day-high-range
description: Estimate the likely range for today's day HIGH of one NSE stock from ~1 year of 5-minute candles plus the current price (and optionally the current time and today's candles so far). Use when the user gives a stock name, current price and 5-min candle data and asks how high the stock may go today, the "maximum" or "day high" range, or the chance of reaching a price.
---

# Day-high range

Gives a statistical range for how high a stock is likely to trade today. The
numbers come from the script, never from judgment. An earlier LLM "pro trader"
review that adjusted numbers by feel lost money, so don't nudge the output by
gut feel.

## What to collect from the user

Required:
1. **Stock symbol** (e.g. `TATASTEEL`).
2. **Current price.**
3. **5-minute candles, ~1 year** as CSV with columns
   `date` (or `datetime`/`timestamp`), `open`, `high`, `low`, `close` (`volume` optional).
   At least 60 full trading days; 1 year is better.

Strongly recommended (ask if missing):
4. **Current time (HH:MM IST).** At 09:20 the rest of the day is still open; at
   14:30 there is little room left. Without it the script assumes the open.
5. **Today's 5-min candles so far**, either as the last day in the same CSV or
   a separate file. These give the high so far, today's open and the gap. If
   the user has no candles, ask for **today's open** and **high so far**.

Optional:
6. **Yesterday's close** (only if the CSV's last full day isn't yesterday).
7. **Upper circuit price**, to cap the range.
8. **Known news**: results day, block deal, order win. The script can't see
   news. Mention that the range doesn't cover it, but don't change the numbers.

## How to run

```bash
.venv/bin/python .claude/skills/day-high-range/scripts/day_high_range.py \
  --csv <candles.csv> --symbol <SYM> --price <current> \
  [--time HH:MM] [--today-csv today.csv] [--open X --high-so-far Y] \
  [--prev-close Z] [--upper-band U] [--json]
```

For shorts, add `--side low` to get the day-LOW range instead. P25 is the
shallowest low, P95 the deepest. Use `--low-so-far` and `--lower-band` in place
of the high-side flags.

If the last day in `--csv` has fewer than 70 candles, the script treats it as
today. Use `--today YYYY-MM-DD` to set today explicitly.

## How it works (explain briefly if asked)

- For each past day it measures how far price rose after the same time of day.
- It divides each rise by that day's volatility (14-day average range %) and
  scales the result by today's volatility.
- It also runs the same calculation on only the 60 past days whose opening gap
  was closest to today's.
- It then predicts each of the last 60 days using only earlier days, and
  counts how often the real high stayed under each level. That shows whether
  the bands can be trusted for this stock.

## How to answer

Keep it short:

- **Lead with the chance of a new high**: "X% chance it goes above today's
  high so far (H)". After the first hour, the day's high is often already in.
- **If it breaks out**: give the `if_new_high` P50 / P90 prices.
- **Likely high: P50 price** (half the days end below it).
- **Usual range: P25 to P75.**
- **Stretch: P90** (about 1 day in 10 goes higher).
- Show the touch-chance table (e.g. "+1%: 42% of days").
- When the similar-gap range differs a lot from the all-days range, show both
  and say which one has more days behind it.
- Report the check line. If P75 or P90 coverage is off by more than ~10
  points (e.g. P90 shows 78%), say the bands are too narrow (or too wide) for
  this stock right now.
- End with one line: this is a range from past behaviour, not a prediction,
  and news days fall outside it.

Never present P95 as "the maximum". The stock can always go higher.

## What it is and isn't good for (tested 2026-12-14)

- **Accurate as a range.** Default `--mode w0.8` measures volatility mostly
  from today's morning range. On 318 momentum_long trade days at 10:45
  (2025 and 2026), it predicted a new high on 74% of days and 74% happened.
  Coverage was 32/51/78/90/93% against targets of 25/50/75/90/95%. On
  ordinary days it matches the old 14-day-only mode. The old mode
  (`--mode atr`) under-shot big-move days badly: its P90 covered only 73%.
- **Not a trade filter.** It couldn't tell momentum_long winners from losers
  (AUC 0.49–0.53). Skipping trades with a low new-high chance cut profit from
  +₹133k to +₹88k or less. Whether a trade wins depends on what price does
  before the high (stops), not only on how high it gets. If the user asks
  "should I take this trade", say this.
- **No help to the other 4 traders either.** I tested 34 rules per trader
  (skip filters, early exits, skill-level targets) on 569 trades. Only about
  5% were ahead in both years, and each of those rested on a handful of
  trades or did no better than a plain fixed-% target. Stocks with fewer than
  120 days of history can't be read at all.
