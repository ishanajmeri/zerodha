"use client";

import { Empty } from "@/components/ui";
import { fmt, usePoll } from "@/lib/api";
import type { RiskEvent } from "@/lib/types";

/** Each trader's screener decision for the session: the stock it picked, or why none qualified. */
export function ScreenerToday({ run, day, live }: { run: string; day: string; live: boolean }) {
  const { data } = usePoll<RiskEvent[]>("/paper/risk-events",
    { run, date: day, rule: "in_play_selection", limit: "50" }, 30_000);
  // newest first: keep each strategy's latest decision, then show them in the order they were made
  const latest = new Map<string, RiskEvent>();
  for (const e of data ?? []) {
    const key = e.strategy_key ?? "—";
    if (!latest.has(key)) latest.set(key, e);
  }
  const rows = [...latest.values()].sort((a, b) => a.created_at.localeCompare(b.created_at));

  return (
    <div className="card section">
      <h2>Screener {live ? "today" : "this session"}</h2>
      {rows.length ? (
        <div className="table-wrap"><table>
          <thead><tr><th>Time</th><th>Strategy</th><th>Pick</th><th>Why none qualified</th></tr></thead>
          <tbody>{rows.map((e) => {
            const picked = (e.context?.symbols as string[] | undefined) ?? [];
            const reason = e.context?.reason as string | null | undefined;
            return (
              <tr key={e.id}><td>{fmt.time(e.created_at)}</td><td className="muted">{e.strategy_key ?? "—"}</td>
                <td>{picked.length ? <span className="pill">{picked.join(", ")}</span> : <span className="muted">none</span>}</td>
                <td className="muted" style={{ whiteSpace: "normal" }}>{picked.length ? "" : reason ?? ""}</td></tr>
            );
          })}</tbody>
        </table></div>
      ) : <Empty>{data ? "No screener decisions yet (each trader picks at its own selection time)" : "Loading…"}</Empty>}
    </div>
  );
}
