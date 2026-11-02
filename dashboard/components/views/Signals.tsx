"use client";

import { useState } from "react";
import { useRun } from "@/components/Header";
import { Empty, ErrorNote, Status } from "@/components/ui";
import { fmt, tone, usePoll } from "@/lib/api";
import { exitLabel, reasonLabel } from "@/lib/labels";
import type { RiskEvent, SignalRow } from "@/lib/types";

// What happened to a signal: why it wasn't traded, or how its trade ended.
function Outcome({ s }: { s: SignalRow }) {
  if (s.status === "executed") {
    if (!s.exit_reason) return <span>{s.position_status === "open" ? "In position" : "Executed"}</span>;
    return (
      <span>
        {exitLabel(s.exit_reason, s.stop_kind)}
        <span className="muted"> at {fmt.num(s.exit_price)}, {fmt.time(s.exit_time)} · </span>
        <span className={tone(s.net_pnl)}>{fmt.signedInr(s.net_pnl)}</span>
      </span>
    );
  }
  if (s.status === "approved") return <span className="muted">Waiting for the entry fill</span>;
  return <span className="muted">{reasonLabel(s.decision_reason)}</span>;
}

// A blocked signal's event is stored as "Signal for X not taken: <code>"; say the code in words.
const message = (e: RiskEvent) =>
  typeof e.context?.symbol === "string" && e.message.endsWith(`: ${e.rule_key}`)
    ? `Signal for ${e.context.symbol} not taken: ${reasonLabel(e.rule_key).toLowerCase()}`
    : e.message;

export function SignalsView() {
  const run = useRun();
  const [day, setDay] = useState("");
  const [showData, setShowData] = useState(false);
  const { data: signals, error } = usePoll<SignalRow[]>("/paper/signals", { run, date: day, limit: "500" }, 15_000);
  const { data: risks } = usePoll<RiskEvent[]>("/paper/risk-events", { run, date: day, limit: "300" }, 15_000);
  const counts = (signals ?? []).reduce<Record<string, number>>((acc, s) => ({ ...acc, [s.status]: (acc[s.status] ?? 0) + 1 }), {});
  // Feed drops log a stale/recovered pair each; they would bury the decisions, so they're opt-in.
  const dataEvents = (risks ?? []).filter((e) => e.rule_key === "market_data").length;
  const shown = (risks ?? []).filter((e) => showData || e.rule_key !== "market_data");

  return (
    <>
      <h1>Signals & risk</h1>
      <p className="sub">Every candidate the strategy produced and what the risk engine decided. Rejected signals show why they weren&apos;t traded; executed ones show how the trade ended.</p>
      <ErrorNote error={error} />
      <div className="filters">
        <label>Session <input type="date" value={day} onChange={(e) => setDay(e.target.value)} /></label>
        <div className="spacer" />
        <span className="muted">{Object.entries(counts).map(([k, v]) => `${v} ${k}`).join(" · ") || "—"}</span>
      </div>
      <div className="card">
        {signals?.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Strategy</th><th>Symbol</th><th>Side</th><th className="num">Close</th>
              <th className="num">Stop</th><th className="num">Score</th><th>Status</th><th>Reason / outcome</th></tr></thead>
            <tbody>{signals.map((s) => (
              <tr key={s.id}><td>{fmt.dateTime(s.created_at)}</td><td className="muted">{s.strategy_key}</td>
                <td>{s.symbol}</td><td>{s.side}</td><td className="num">{fmt.num(s.entry_reference)}</td>
                <td className="num">{fmt.num(s.stop_reference)}</td><td className="num">{fmt.num(s.score)}</td>
                <td><span className="pill">{s.status}</span></td><td><Outcome s={s} /></td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>{signals ? "No signals" : "Loading…"}</Empty>}
      </div>
      <div className="card section">
        <div className="filters">
          <h2>Risk events</h2>
          <div className="spacer" />
          <label><input type="checkbox" checked={showData} onChange={(e) => setShowData(e.target.checked)} /> Show
            market-data events ({dataEvents})</label>
        </div>
        {shown.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Time</th><th>Strategy</th><th>Severity</th><th>Rule</th><th>Message</th></tr></thead>
            <tbody>{shown.map((e) => (
              <tr key={e.id}><td>{fmt.dateTime(e.created_at)}</td><td className="muted">{e.strategy_key ?? "—"}</td>
                <td><Status tone={e.severity === "critical" ? "critical" : e.severity === "warning" ? "warning" : "idle"}>{e.severity}</Status></td>
                <td className="muted">{reasonLabel(e.rule_key)}</td><td style={{ whiteSpace: "normal" }}>{message(e)}</td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>{risks ? "No risk events" : "Loading…"}</Empty>}
      </div>
    </>
  );
}
