"use client";

import { useMemo, useState } from "react";
import { DAY_P50_HEADER_TITLE, DayP50 } from "@/components/DayP50";
import { useRun } from "@/components/Header";
import { Empty, ErrorNote } from "@/components/ui";
import { fmt, tone, usePoll } from "@/lib/api";
import type { Trade } from "@/lib/types";

const REASONS: Record<string, string> = {
  target: "Target", stop: "Stop", time_exit: "Time exit", manual_exit: "Manual exit", stale_session: "Stale session", end_of_data: "End of data",
};

export function TradesTable({ trades, compact = false }: { trades: Trade[]; compact?: boolean }) {
  if (!trades.length) return <Empty>No trades</Empty>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            {compact ? null : <th>Date</th>}
            <th>Symbol</th><th>Side</th><th className="num">Qty</th>
            <th>Entry</th><th className="num">Entry ₹</th><th className="num" title={DAY_P50_HEADER_TITLE}>Day P50 ₹</th>
            <th>Exit</th><th className="num">Exit ₹</th>
            <th>Reason</th><th className="num">Gross</th><th className="num">Charges</th><th className="num">Net</th>
            <th className="num">R</th>
          </tr>
        </thead>
        <tbody>
          {trades.map((t) => (
            <tr key={t.id}>
              {compact ? null : <td>{fmt.day(t.session_date)}</td>}
              <td>{t.symbol}</td>
              <td><span className="pill">{t.side}</span></td>
              <td className="num">{t.qty}</td>
              <td>{fmt.time(t.entry_time)}</td>
              <td className="num">{fmt.num(t.entry_price)}</td>
              <td className="num"><DayP50 side={t.side} entry={t.entry_price} range={t.day_range} /></td>
              <td>{fmt.time(t.exit_time)}</td>
              <td className="num">{fmt.num(t.exit_price)}</td>
              <td>{REASONS[t.exit_reason ?? ""] ?? t.exit_reason ?? "—"}</td>
              <td className={`num ${tone(t.gross_pnl)}`}>{fmt.signedInr(t.gross_pnl)}</td>
              <td className="num">{fmt.inr(t.fees)}</td>
              <td className={`num ${tone(t.net_pnl)}`}><b>{fmt.signedInr(t.net_pnl)}</b></td>
              <td className={`num ${tone(t.r_multiple)}`}>{t.r_multiple == null ? "—" : Number(t.r_multiple).toFixed(2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function toCsv(trades: Trade[]): string {
  const cols: (keyof Trade)[] = ["session_date", "symbol", "side", "qty", "entry_time", "entry_price", "exit_time",
    "exit_price", "exit_reason", "gross_pnl", "fees", "slippage", "net_pnl", "r_multiple"];
  const esc = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  return [cols.join(","), ...trades.map((t) => cols.map((c) => esc(t[c])).join(","))].join("\n");
}

export function TradesView() {
  const run = useRun();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [symbol, setSymbol] = useState("");
  const [side, setSide] = useState("");
  const [reason, setReason] = useState("");
  const { data, error } = usePoll<Trade[]>("/paper/trades", { run, from, to, symbol: symbol || undefined, limit: "5000" }, 30_000);

  const rows = useMemo(
    () => (data ?? []).filter((t) => (!side || t.side === side) && (!reason || t.exit_reason === reason)),
    [data, side, reason],
  );
  const net = rows.reduce((s, t) => s + Number(t.net_pnl), 0);
  const fees = rows.reduce((s, t) => s + Number(t.fees), 0);
  const wins = rows.filter((t) => Number(t.net_pnl) > 0).length;

  const download = () => {
    const blob = new Blob([toCsv(rows)], { type: "text/csv" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `paper-trades-${run}.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  return (
    <>
      <h1>Trades</h1>
      <p className="sub">Every closed paper trade with its charges. Net = gross − all Zerodha charges; slippage is already in the fill prices.</p>
      <ErrorNote error={error} />
      <div className="filters">
        <label>From <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label>To <input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
        <input placeholder="Symbol" value={symbol} onChange={(e) => setSymbol(e.target.value.toUpperCase())} style={{ width: 120 }} />
        <select value={side} onChange={(e) => setSide(e.target.value)} aria-label="Side">
          <option value="">Long & short</option><option value="long">Long</option><option value="short">Short</option>
        </select>
        <select value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Exit reason">
          <option value="">All exits</option>
          {Object.entries(REASONS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <div className="spacer" />
        <span className="muted">
          {rows.length} trades · {rows.length ? fmt.pct(wins / rows.length, 0) : "—"} winners · charges {fmt.inr(fees)} · net{" "}
          <b className={tone(net)}>{fmt.signedInr(net)}</b>
        </span>
        <button onClick={download} disabled={!rows.length}>Export CSV</button>
      </div>
      <div className="card">{data ? <TradesTable trades={rows} /> : <p className="muted">Loading…</p>}</div>
    </>
  );
}
