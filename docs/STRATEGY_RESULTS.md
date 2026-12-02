# Strategy results

**Backtest period:** 1 Feb 2025 – 20 Nov 2026 (about 22 months), on Kite 5-minute candles.
**Settings:** the current live settings in `.env` and `docker-compose.yml` (as of 26 Nov 2026).
**Money:** ₹80,000 in total, as two ₹40,000 pots. No leverage.
All rupee numbers are **after brokerage, taxes and slippage**.

How the strategies share money (same as live):
- drift_short and drift_late share the **drift pot**. drift_late only trades on days drift_short didn't.
- noise_breakout has the **noise pot**.
- momentum_long borrows a free pot at 10:45. It used ₹80k on 136 days, when both pots were free.

Words used below:
- **Total profit**: all winning trades added up.
- **Total loss**: all losing trades added up.
- **Net**: total profit + total loss, which is what you actually keep.
- **Profit factor**: total profit ÷ total loss. Above 1 means it makes money; 2 means ₹2 earned for every ₹1 lost.
- **Max drawdown**: the biggest drop from a high point before it recovered.

---

## 1. Summary (whole period)

| Strategy       | Trades | Wins | Losses | Win %  | Total profit | Total loss | **Net**      | Return on its money     |
|----------------|-------:|-----:|-------:|-------:|-------------:|-----------:|-------------:|-------------------------|
| drift_short    | 113    | 75   | 38     | 66.4%  | ₹28,969      | −₹15,152   | **₹13,816**  | 34.5% of ₹40k           |
| drift_late     | 67     | 47   | 20     | 70.1%  | ₹19,401      | −₹8,464    | **₹10,936**  | 27.3% of ₹40k           |
| noise_breakout | 100    | 65   | 35     | 65.0%  | ₹65,187      | −₹21,198   | **₹43,989**  | 110.0% of ₹40k          |
| momentum_long  | 280    | 174  | 106    | 62.1%  | ₹1,31,900    | −₹77,654   | **₹54,246**  | 67.8% of ₹80k (borrowed)|
| **All**        | **560**| **361** | **199** | **64.5%** | **₹2,45,456** | **−₹1,22,469** | **₹1,22,987** | **153.7% of ₹80k** |

- The **drift pot** (drift_short + drift_late together) made ₹24,752, which is **61.9%** of its ₹40k.
- The account made about **₹5,700 a month** on average.

### Who made the money

| Strategy       | Net       | Share of total profit |
|----------------|----------:|----------------------:|
| momentum_long  | ₹54,246   | 44.1% |
| noise_breakout | ₹43,989   | 35.8% |
| drift_short    | ₹13,816   | 11.2% |
| drift_late     | ₹10,936   | 8.9%  |

---

## 2. Per trade

| Strategy       | Avg win | Avg loss | Avg trade | Best trade | Worst trade | Profit factor |
|----------------|--------:|---------:|----------:|-----------:|------------:|--------------:|
| drift_short    | ₹386    | −₹399    | ₹122      | ₹1,169     | −₹644       | 1.91 |
| drift_late     | ₹413    | −₹423    | ₹163      | ₹957       | −₹633       | 2.29 |
| noise_breakout | ₹1,003  | −₹606    | ₹440      | ₹8,553     | −₹853       | 3.08 |
| momentum_long  | ₹758    | −₹733    | ₹194      | ₹4,128     | −₹1,390     | 1.70 |
| **All**        | ₹680    | −₹615    | ₹220      | ₹8,553     | −₹1,390     | 2.00 |

- The drift strategies win small and lose small, about the same size each time. They profit by winning more often.
- noise_breakout's wins are bigger than its losses, and a few big days (up to ₹8.5k) carry a lot of its profit.
- momentum_long's worst trades (−₹1.4k) are on days it trades with the full ₹80k.

---

## 3. Risk and costs

| Strategy       | Max drawdown | As % of its money | Fees + taxes paid |
|----------------|-------------:|------------------:|------------------:|
| drift_short    | ₹2,827       | 7.1% of ₹40k      | ₹4,411  |
| drift_late     | ₹1,812       | 4.5% of ₹40k      | ₹2,812  |
| noise_breakout | ₹4,329       | 10.8% of ₹40k     | ₹4,043  |
| momentum_long  | ₹6,020       | 7.5% of ₹80k      | ₹16,305 |
| **All**        | ₹6,347       | 7.9% of ₹80k      | ₹27,570 |

Costs took about **₹27.6k**, about 18% of what the trades made before costs (₹1.51 lakh). momentum_long pays the most because it trades most often.

---

## 4. Year by year

All four strategies made money in **both** years. That is the bar every rule change has to pass.

### 2025 (Feb – Dec, 11 months)

| Strategy       | Trades | Win %  | Total profit | Total loss | **Net**     | Return             | Max drawdown |
|----------------|-------:|-------:|-------------:|-----------:|------------:|--------------------|-------------:|
| drift_short    | 61     | 67.2%  | ₹14,823      | −₹7,413    | **₹7,410**  | 18.5% of ₹40k      | ₹1,608 |
| drift_late     | 32     | 75.0%  | ₹9,987       | −₹4,457    | **₹5,531**  | 13.8% of ₹40k      | ₹1,520 |
| noise_breakout | 45     | 64.4%  | ₹20,104      | −₹8,149    | **₹11,956** | 29.9% of ₹40k      | ₹4,329 |
| momentum_long  | 131    | 63.4%  | ₹56,093      | −₹35,800   | **₹20,292** | 25.4% of ₹80k      | ₹5,681 |
| **All**        | **269**| **65.8%** | **₹1,01,007** | **−₹55,819** | **₹45,188** | **56.5% of ₹80k** | ₹4,094 |

### 2026 (Jan – 20 Nov, ~10.7 months)

| Strategy       | Trades | Win %  | Total profit | Total loss | **Net**     | Return             | Max drawdown |
|----------------|-------:|-------:|-------------:|-----------:|------------:|--------------------|-------------:|
| drift_short    | 52     | 65.4%  | ₹14,146      | −₹7,739    | **₹6,406**  | 16.0% of ₹40k      | ₹2,827 |
| drift_late     | 35     | 65.7%  | ₹9,413       | −₹4,008    | **₹5,406**  | 13.5% of ₹40k      | ₹1,812 |
| noise_breakout | 55     | 65.5%  | ₹45,083      | −₹13,049   | **₹32,033** | 80.1% of ₹40k      | ₹2,050 |
| momentum_long  | 149    | 61.1%  | ₹75,807      | −₹41,853   | **₹33,954** | 42.4% of ₹80k      | ₹6,020 |
| **All**        | **291**| **63.2%** | **₹1,44,449** | **−₹66,650** | **₹77,799** | **97.2% of ₹80k** | ₹6,347 |

2026 was much better than 2025, mainly because noise_breakout and momentum_long did better.
The drift strategies were steady in both years.

---

## 5. Real paper trading so far (not a backtest)

The live paper traders, 22 Oct – 20 Nov 2026. Some of these trades ran on older settings, and the
rules have changed several times since.

| Strategy       | Trades | Wins | Total profit | Total loss | **Net**   |
|----------------|-------:|-----:|-------------:|-----------:|----------:|
| drift_short    | 13     | 8    | ₹639         | −₹1,026    | **−₹387** |
| drift_late     | 2      | 1    | ₹3           | −₹214      | **−₹212** |
| noise_breakout | 7      | 2    | ₹751         | −₹1,705    | **−₹954** |
| momentum_long  | 5      | 4    | ₹1,191       | −₹15       | **₹1,176**|
| **All**        | **27** | **15** | **₹2,584** | **−₹2,960** | **−₹377** |

27 trades is too few to judge anything. It is still worth knowing that so far, paper results
are much worse than the backtest. No paper trades are recorded after 20 Nov.

---

## 6. Read this before trusting the numbers

- **These are backtests.** The rules were tuned on this same period, so the real result will
  probably be lower. A common rule of thumb is to expect about half.
- **The current rules have little paper history.** Most of the filters were added in November 2026.
- **momentum_long is experimental.** It rests on one stock a day and on a small time window.
- **Fills are simulated.** Real limit orders may fill less often, and real market orders may slip more.

---

*How these numbers were made: each trader's current settings were backtested on its own
(`app.research.screened.screened_backtest`, the stocks from the saved daily pools). The results were then
combined with the live capital rules: drift_late is dropped on drift_short days, and momentum_long is sized
on ₹40k when one pot is free, on ₹80k when both are, and skipped when neither is. Paper numbers come
from the `trades` table.*
