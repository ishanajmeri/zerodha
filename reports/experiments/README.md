# Five-strategy paper research

The default paper trader configuration now uses **lower_losses**. It reduced total losing-trade costs and increased the maximum drawdown. The alternative **paper** profile had a smaller peak-to-trough loss. The original 669-trade run is archived in [baseline_trades.csv](baseline_trades.csv).

## Portfolio results in rupees

| Profile | Trades | Wins | Losses on losing trades | 2025 net | 2026 net | Combined net | Max daily-close drawdown |
|---|---:|---:|---:|---:|---:|---:|---:|
| Existing | 669 | 62.03% | 23,26,109 | 7,82,179 | 12,18,579 | 20,00,757 | 79,684 |
| Paper | 659 | 62.82% | 22,48,119 | 8,24,805 | 12,78,254 | 21,03,059 | 74,368 |
| Lower losses | 644 | 63.35% | 21,40,381 | 8,64,840 | 12,87,779 | 21,52,619 | 87,434 |

The worst single day remained a loss of ₹25,335 across all three. The paper profile turned November 2026 from −₹18,254 to +₹14,525. December through the 23rd still lost ₹29,135. All P&L includes modelled fees and slippage. The existing ₹2.5 lakh account, two allocations, maximum 5× leverage and compounding from December 1, 2026 are unchanged.

## Entry decisions

| Trader | Change and evidence |
|---|---|
| order_fade | Keep the existing rule. Moving the stop after a half-risk gain lifted the win rate but reduced 2026 strategy net by roughly ₹60,000 in the first trial. |
| drift_short | Skip the highest-ranked stock if the first five-minute candle rose more than 0.30% from its open. The trade slot stays available for later strategies. Drift short itself earned ₹4,871 less across both years. The portfolio benefited from redeploying capital. |
| noise_breakout | Keep market entry. The lower-loss profile also skips a pick when the prior three sessions averaged more than 5% daily range relative to close. This lowered losing-trade totals but increased portfolio drawdown. |
| drift_late | Keep existing entry and exit. Only 19 training trades. None of the tested changes raised its 2025 net while lowering losses. |
| momentum_long | Use a buy limit at the 10:40–10:45 candle close, valid only for the next five minutes. No chase. The benefit depends on fill quality. Under strict fills the drift filter alone earned ₹802 more than the two changes together. |

## Evidence and limits

The replay reproduces all 669 baseline trades to within ₹0.000001 per trade. It uses 940 candidate stock-days including blocked signals. Both allocations are recomputed every day. These are five-minute simulations with the original ranking, priority, news and eligibility assumptions. The first 25 sessions warmed up features. December 24 was truncated. There were 462 evaluated days. Historical MIS membership and leverage are approximated for dates without snapshots. The five-second priority delay, liquidity, queue position and intrabar price order cannot be reconstructed exactly.

[Training](training.csv) covers 74 single-strategy variations plus five baselines. The [initial plan](plan.json) selected using 2025 alone improved 2026 net by ₹24,891 under standard fills, but lost ground under stricter fills. A few apparent fills on flat breakout candles drove the result, including POLICYBZR on September 24, 2026. That plan was rejected. The two revised profiles were selected after examining both years. They are exploratory. The existing strategies had also seen parts of both years during earlier development.

| Execution model | Baseline net | Paper net | Difference |
|---|---:|---:|---:|
| Standard, 3 bps | ₹20,00,757 | ₹21,03,059 | +₹1,02,302 |
| 6 bps | ₹18,11,366 | ₹19,40,878 | +₹1,29,511 |
| 10 bps | ₹14,34,221 | ₹16,83,693 | +₹2,49,472 |
| Strict limit fills | ₹20,02,767 | ₹20,78,392 | +₹75,625 |

Slippage affects market fills and stops. Raising it favors limit entries. Strict fills require a one-basis-point trade through every limit and give no opening-price improvement. All drift caps tested from 0.20% to 0.40% beat the baseline in both execution models over the combined period.

The paper profile beat baseline in 14 of 23 months. Removing the three best incremental days leaves ₹21,291 of improvement. Resampling paired monthly differences 20,000 times gives a rough 95% range of −₹38,069 to +₹2,49,918. This includes zero and ignores strategy selection bias. Future profitability is uncertain. Forward-test on unseen sessions and record missed limits and realized prices before deciding whether to keep the change.

## Reproduction

From the repository root, with the original flow reports and database available, run

```sh
bash scripts/backend-env.sh .venv/bin/python scripts/strategy_lab.py cache train compare
```

Omit `cache` to reuse the local candidate bars for the same run. The cache is built from the original selection data and PostgreSQL. The remaining steps are offline. Run `bash scripts/backend-env.sh .venv/bin/python scripts/strategy_lab.py verify` to check both the archived baseline and the configured lower-loss trades. The lower-loss settings are in the main project configuration. The alternative paper overlay restores the original noise settings when explicitly included alongside docker-compose.yml.

- [Monthly comparisons](monthly.csv) and [daily net differences](daily.csv)
- [Per-strategy, yearly and execution scenarios](comparison.csv)
- [Paper trades](paper_trades.csv) and [lower-loss trades](lower_losses_trades.csv)
- [Robustness](robustness.csv) and [threshold sensitivity](thresholds.csv)
- [Paper settings](paper.compose.yaml) and [lower-loss settings](lower_losses.compose.yaml)
