# How the bot works (simple version)

Paper trading only. Intraday (MIS) only. Everything is closed the same day.

Settings live in `.env` (drift_short) and `docker-compose.yml` (the other traders).
If this doc and those files disagree, the files are right.

---

## 1. The big picture

```
 Night / 08:30         09:15 market opens                         15:15
 ─────────────         ─────────────────────────────────────────────────
 Build the POOL   →    Each trader waits for its time  →  SCREEN the pool
 (~500 stocks)         → picks 1 stock → enters → manages → exits
```

There are 5 traders. Each one is a separate Docker container running one strategy:

| Container           | Strategy        | Direction  | Picks at | Exits by |
|---------------------|-----------------|------------|----------|----------|
| `trader`            | drift_short     | Short      | 09:20    | 13:30    |
| `trader-drift-late` | drift_late      | Short      | 10:15    | 14:30    |
| `trader-noise`      | noise_breakout  | Long/Short | 09:45    | 15:15    |
| `trader-momentum`   | momentum_long   | Long       | 10:45    | 15:15    |
| `trader-fade`       | order_fade      | Short      | 09:20    | 15:15    |

Plus:
- `scanner`: watches stocks and records breakdowns. Read-only, it never trades.
- `dashboard`: website at http://127.0.0.1:3000 to see signals, trades and P&L.

---

## 2. Money

- Two pots of **₹40,000** each, ₹80k in total. No leverage.
  - **Drift pot**: used by drift_short, or by drift_late if drift_short didn't trade.
  - **Noise pot**: used by noise_breakout.
- **momentum_long has no pot of its own.** It borrows a pot that is still unused at 10:45.
  If both pots are unused, it trades with both (₹80k).
- **order_fade trades the drift pot and goes first** (from 2026-12-09). On a day it enters at 09:20,
  drift_short and drift_late do not trade and momentum_long cannot borrow that pot. drift_short waits 5 seconds
  at 09:20 so that order_fade's entry is on record before it decides.
- Each trader takes **max 1 trade per day** and stops for the day after losing **₹800**.

**How many shares?**
```
shares = risk per trade ÷ (distance from entry to stop)
         but never more than the pot can buy
```
Example: risk ₹600, entry ₹500, stop ₹505 → ₹5 risk per share → 120 shares (₹60k).
The pot is only ₹40k, so it buys 80 shares instead.

Risk per trade: ₹600 for drift traders, ₹800 for noise and momentum.

---

## 3. Step 1: Build the stock pool (every morning)

Only the `trader` container builds it. The others wait for it (until 09:10; after that they use the latest pool).

**When:** around 02:30 at night (with yesterday's Kite login), or again from 08:30 if that failed.
→ **You must be logged in to Kite** for this to work.

**How:**
1. Download Zerodha's **MIS list**: stocks that allow intraday trading and shorting.
2. For each of those stocks, download the last ~40 days of daily candles.
3. Keep a stock only if it passes all of these:

| Check                      | Rule                        |
|----------------------------|-----------------------------|
| On Zerodha MIS list        | yes                         |
| Yesterday's close          | ₹50 to ₹40,000              |
| Average daily turnover     | ≥ ₹30 crore (last 20 days)  |
| History                    | ≥ 25 trading days           |

4. For the stocks that pass (~500), download 5-minute candles for recent days. Strategies need them
   to calculate things like "drift" and "usual volume".
5. Save the pool in the `stock_pool` table, including the reason each stock was dropped.

The pool is **shared** and loose on purpose. Each strategy then applies its own stricter filters.

---

## 4. Step 2: Watch the market live

- Each trader connects to Kite's live price feed (ticks) for every stock in the pool, plus NIFTY 50.
- Ticks are turned into **5-minute candles** (09:15-09:20 is bar 0, 09:20-09:25 is bar 1, and so on).
- For every stock the trader also knows:
  - **gap**: today's open vs yesterday's close
  - **VWAP**: average price weighted by volume, today
  - **rvol**: volume so far today vs normal volume by this time of day
  - **drift**: how much the stock usually falls *during market hours* (average over the last 20 days)
  - **noise band**: how far the stock usually moves from the open by this time of day

---

## 5. Step 3: Screen (pick the stock) + Strategy rules

At its time, each trader takes the pool, removes stocks that fail its filters,
ranks the rest, and keeps **only the #1 stock**. If no stock passes, it doesn't trade that day.

Then the strategy checks that stock again and decides the entry, stop and exits.

### A. drift_short: "short the stock that keeps falling during the day"

**Idea:** some stocks go up overnight but fall during market hours, day after day.
Short the one that does this most.

**Picks at 09:20** (after the first candle closes).

**Day filter (NIFTY):** NIFTY must open between **-0.3% and 0%** vs yesterday.
- Opened up → skip (market is strong).
- Opened down more than 0.3% → skip (market often bounces back).

**Stock filters:**
- Average drift ≤ -0.10% per day (it really does fall during the day)
- Gap ≥ -0.5% (not already crashed at the open)
- First candle closed ≤ 0.25% above VWAP (not bouncing)
- First candle closed ≤ 1.1% above yesterday's close (not rallying)
- Turnover ≥ ₹30 crore, price ₹50-₹5,000

**Rank:** biggest average drift down → #1.

Skip the top pick if the first candle closed more than 0.30% above its open.
The drift allocation remains available for later strategies. This check applies only to drift_short.

**Entry:** **limit sell** at the first candle's close. Valid only for the next 5 minutes.
If price doesn't reach it, no trade.

**Stop:** just above the first candle's high (+0.1%), but at least 1% away.

**Exits (whichever happens first):**
1. Stop hit → loss
2. **Target** = 2 × the risk (e.g. risk ₹5/share → take profit at ₹10/share)
3. **Profit lock**: once a candle closes 0.8% in profit, move the stop to 0.4% profit
4. **13:30** → close whatever is open

---

### B. drift_late: "backup short at 10:15"

**Idea:** same as drift_short, but later. For days drift_short didn't trade.

**Only if** drift_short has not opened a trade today (it uses the same pot).

**Picks at 10:15.**

**Day filter (NIFTY):**
- NIFTY opened flat or up (gap ≥ 0%)
- But at 10:15 NIFTY is **below its open** (market turning weak)

**Stock filters:**
- Average drift ≤ **-1.0%** per day (stronger drifters only)
- At or below VWAP at 10:15
- Same price, turnover and gap checks as drift_short

**Rank:** biggest drift down → #1.

**Entry:** limit sell at the 10:10 candle's close (valid 5 minutes).

**Stop:** above that candle's high, at least **1.25%** away.

**Exits:** same as drift_short (stop, 2× target, 0.8% → 0.4% lock), but time exit at **14:30**.

---

### C. noise_breakout: "ride a strong break out of the normal range"

**Idea:** every stock has a normal distance it moves from the open by 09:45 (its "noise band").
When a stock breaks far outside it, the move often continues.

**Picks at 09:45.** Can go **long or short**.

**The band:**
- Upper = higher of (today's open, yesterday's close) + normal move
- Lower = lower of (today's open, yesterday's close) − normal move
- Above upper → **long**. Below lower → **short**.

**Stock filters:**
- At least **2× the normal move** beyond the band (a clear break)
- Close at least **1.7% beyond VWAP** in the trade direction
- Gapped the same way (long needs a gap up, short needs a gap down)
- Turnover ≥ ₹100 crore, price up to ₹40,000, no index ETFs
- Yesterday's high was less than 10% above yesterday's low (after a wilder day than that, no trade)

**Rank:** furthest beyond the band → #1.
Skip the top pick if its average daily range over the previous three sessions exceeds 5%
or the history is missing. Each day's range is (high − low) divided by that day's close.

**Entry:** at market, just after 09:45.

**Stop:** 2% from entry.

**Exits (whichever first):**
1. Stop hit
2. **Every 30 min** (10:15, 10:45, 11:15 …): if the candle closes back inside the band or on the wrong
   side of VWAP → exit
3. **Breakeven lock**: once a candle closes 1.3% in profit, move the stop to 0.5% profit
4. **Giveback lock**: once a candle closes 3% in profit, keep at least 70% of the best gain
5. **15:15** → close

---

### D. momentum_long: "buy the day's strongest stock at 10:45" (experimental)

**Idea:** the stock with the heaviest buying by mid-morning often keeps going up into the close.

**Only if** a pot is free at 10:45 (noise didn't trade, or neither drift trader did).

**Picks at 10:45.** Long only.

**Stock filters:**
- Up **0.5% to 6%** from today's open
- In the **top 30%** of today's high-low range (near the high)
- Above VWAP
- Volume ≥ **2.5×** normal for this time
- Did not fall 0.3% or more in the last 15 minutes (not rolling over)
- Average daily range over the last 3 days > 2% (not a quiet stock)
- Turnover ≥ ₹50 crore, no index ETFs

**Rank:** highest relative volume → #1.

**Entry:** At 10:45 place a limit buy at the close of the 10:40 candle.
The order expires at 10:50 if it hasn't filled.

**Stop:** 1.5% below the signal candle's close.

**Exits (whichever first):**
1. Stop hit
2. **Target**: 5/1.5 times the distance between fill and stop, about 5% above entry for a fill at the limit
3. **Breakeven lock**: once a candle closes 0.8% in profit, move the stop to 0.25% profit
4. **Giveback lock**: once a candle closes 3% in profit, keep at least 65% of the best gain
5. **15:15** → close

---

### E. order_fade: "short the gap-up after an order win" (experimental)

**Idea:** a stock that opens sharply higher on an order-win announcement often gives the jump back during the day.

**The news list:** the trader reads NSE's corporate announcements before the open and again just after 09:15.
A stock is on the list if it announced an order win (NSE subjects "Bagging/Receiving of orders/contracts" or
"Awarding of order(s)/contract(s)") between yesterday's close (15:30) and today's open (09:15), and did not
also publish financial results in that time.
If NSE can't be read, there is **no trade** that day (the dashboard shows a warning).

**Picks at 09:20.** Short only.

**Stock filters:**
- On today's news list
- Opened **1% or more** above yesterday's close
- First candle's volume ≥ **2.5×** normal for 09:15-09:20
- Turnover ≥ ₹30 crore, price up to ₹40,000, no index ETFs

**Rank:** biggest gap up → #1.

**Entry:** at market, just after 09:20. Do not move it later: in backtests the edge is gone by about 09:26.

**Stop:** 2% above the 09:20 price.

**Exits (whichever first):**
1. Stop hit
2. **15:15** → close

No target and no profit lock.

---

## 6. Step 4: Enter and manage the trade

Same for every strategy:

1. The strategy gives a **signal**: side, stop, target.
2. **Risk checks.** The signal is rejected if any of these is true:
   - Too late in the day (past the entry cut-off)
   - Daily loss limit already hit
   - Already took today's 1 trade
   - The pot is being used by another trader
   - Live data is stale (no fresh prices)
   - Short not allowed on that stock
3. Calculate the number of shares (see section 2).
4. **Paper fill**: market orders fill at the live price plus a little slippage;
   limit orders fill at the limit price. Brokerage and taxes are included.
5. While the trade is open:
   - **Every tick:** check stop and target.
   - **Every 5-min candle:** the strategy can tighten the stop (profit locks) or ask to exit.
     The stop only moves in your favour, never back.
   - **At the time exit:** close everything.
6. Everything is saved in the database. The dashboard reads it from there.

You can also exit a trade by hand from the dashboard (Positions page).

---

## 7. One normal day (timeline)

| Time   | What happens                                                         |
|--------|----------------------------------------------------------------------|
| 02:30  | Pool built with yesterday's Kite login (if still valid)              |
| 08:30  | Pool rebuilt if the night build failed (log in to Kite before this)  |
| 09:15  | Market opens; traders start building 5-min candles                   |
| 09:15  | **order_fade** re-reads NSE's announcements (the overnight list)     |
| 09:20  | **drift_short** picks 1 stock, places a limit short (stands aside if order_fade entered) |
| 09:20  | **order_fade** shorts the biggest order-win gap-up (or nothing)      |
| 09:45  | **noise_breakout** picks 1 stock (or nothing)                        |
| 10:15  | **drift_late** picks 1 stock, only if drift_short didn't trade       |
| 10:45  | **momentum_long** picks 1 stock, only if a pot is free               |
| 13:30  | drift_short closes                                                   |
| 14:30  | drift_late closes                                                    |
| 15:15  | noise_breakout, momentum_long and order_fade close                   |

---

## 8. Things that break it

- **Not logged in to Kite** → no pool, no live data, no trades.
- **Mac goes to sleep** → the trader freezes and misses the day. Keep the Mac awake (e.g. `caffeinate`).
- **Stale data** → no new entries until fresh prices come in.
- **NSE announcements blocked or changed** → order_fade has no list and does not trade (the others are unaffected).

---

## 9. Where to find things in the code

| What                         | File                                           |
|------------------------------|------------------------------------------------|
| Pool build                   | `backend/app/market/pool.py`                   |
| NSE order-win announcements  | `backend/app/market/news.py`, `backend/app/trading/news.py` |
| Stock filters + ranking      | `backend/app/research/universe.py`             |
| Drift, rvol, noise band math | `backend/app/research/indicators.py`           |
| Strategies                   | `backend/app/strategies/*.py`                  |
| Risk + position size         | `backend/app/trading/risk.py`                  |
| Live session (entry/exit)    | `backend/app/trading/session.py`               |
| Trader daily loop            | `backend/app/trading/run.py`                   |
| Scanner (read-only)          | `backend/app/scanner/`                         |
| Settings                     | `.env` and `docker-compose.yml`                |
