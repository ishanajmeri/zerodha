import { fmt } from "@/lib/api";
import type { DayRange } from "@/lib/types";

/** Day-range P50 as of the entry (day-high-range skill): the day high for a long, the day low for a short. */
export function DayP50({ side, entry, range }: { side: "long" | "short"; entry: string | number; range: DayRange | null }) {
  if (!range) return <span className="muted" title="Not enough price history for this stock (needs 60+ sessions), or not worked out yet">—</span>;
  const pct = (range.p50 / Number(entry) - 1) * 100;
  const what = side === "long" ? "high" : "low";
  const title = `Estimate as of the entry, from the past year of 5-minute candles: on half of similar days the day ${what} ` +
    `stopped ${side === "long" ? "below" : "above"} ₹${range.p50} (P75 ₹${range.p75}). Chance of a new day ${what} after the entry: ` +
    `${range.new_extreme_chance}%. A description of the day, not a target: selling at P50 lost money in backtests.`;
  return (
    <span title={title}>
      {fmt.num(range.p50)} <span className="muted" style={{ fontSize: 12 }}>({pct > 0 ? "+" : ""}{pct.toFixed(2)}%)</span>
    </span>
  );
}

export const DAY_P50_HEADER_TITLE = "Day-high P50 for a long, day-low P50 for a short, estimated at the entry. Hover a value for details.";
