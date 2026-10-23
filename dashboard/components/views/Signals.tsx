"use client";

import { useState } from "react";
import { useRun } from "@/components/Header";
import { Empty, ErrorNote, Status } from "@/components/ui";
import { fmt, usePoll } from "@/lib/api";
import type { RiskEvent, SignalRow } from "@/lib/types";

export function SignalsView() {
  const run = useRun();
  const [day, setDay] = useState("");
  const { data: signals, error } = usePoll<SignalRow[]>("/paper/signals", { run, date: day, limit: "500" }, 15_000);
  const { data: risks } = usePoll<RiskEvent[]>("/paper/risk-events", { run, limit: "300" }, 15_000);
  const counts = (signals ?? []).reduce<Record<string, number>>((acc, s) => ({ ...acc, [s.status]: (acc[s.status] ?? 0) + 1 }), {});

  return (
    <>
      <h1>Signals & risk</h1>
      <p className="sub">Every candidate the strategy produced and what the risk engine decided. Rejected signals show why they weren&apos;t traded.</p>
      <ErrorNote error={error} />
      <div className="filters">
        <label>Session <input type="date" value={day} onChange={(e) => setDay(e.target.value)} /></label>
        <div className="spacer" />
        <span className="muted">{Object.entries(counts).map(([k, v]) => `${v} ${k}`).join(" · ") || "—"}</span>
      </div>
      <div className="card">
        {signals?.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Symbol</th><th>Side</th><th>Trigger</th><th className="num">Close</th>
              <th className="num">Stop</th><th className="num">Score</th><th>Status</th><th>Reason</th></tr></thead>
            <tbody>{signals.map((s) => (
              <tr key={s.id}><td>{fmt.dateTime(s.created_at)}</td><td>{s.symbol}</td><td>{s.side}</td>
                <td className="muted">{s.signal_type}</td><td className="num">{fmt.num(s.entry_reference)}</td>
                <td className="num">{fmt.num(s.stop_reference)}</td><td className="num">{fmt.num(s.score)}</td>
                <td><span className="pill">{s.status}</span></td><td className="muted">{s.decision_reason ?? ""}</td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>{signals ? "No signals" : "Loading…"}</Empty>}
      </div>
      <div className="card section">
        <h2>Risk events</h2>
        {risks?.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Severity</th><th>Rule</th><th>Message</th></tr></thead>
            <tbody>{risks.map((e) => (
              <tr key={e.id}><td>{fmt.dateTime(e.created_at)}</td>
                <td><Status tone={e.severity === "critical" ? "critical" : e.severity === "warning" ? "warning" : "idle"}>{e.severity}</Status></td>
                <td className="muted">{e.rule_key}</td><td style={{ whiteSpace: "normal" }}>{e.message}</td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>No risk events</Empty>}
      </div>
    </>
  );
}
