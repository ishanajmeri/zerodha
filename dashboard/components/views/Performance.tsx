"use client";

import { useState } from "react";
import { DailyPnlChart, EquityChart } from "@/components/charts";
import { useRun } from "@/components/Header";
import { Empty, ErrorNote, Tile } from "@/components/ui";
import { fmt, tone, usePoll } from "@/lib/api";
import type { Performance } from "@/lib/types";

export function PerformanceView() {
  const run = useRun();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const { data, error } = usePoll<Performance>("/paper/performance", { run, from, to }, 30_000);
  const s = data?.summary;

  return (
    <>
      <h1>Performance</h1>
      <p className="sub">Paper results after Zerodha charges and slippage. Judge the strategy over many sessions, not a single day.</p>
      <ErrorNote error={error} />
      <div className="filters">
        <label>From <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
        <label>To <input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
      </div>
      {!data ? <p className="muted">Loading…</p> : !s || s.trades === 0 ? (
        <div className="card"><Empty>No closed paper trades yet</Empty></div>
      ) : (
        <>
          <div className="card hero">
            <div>
              <div className="label">Net P&L · {s.days} sessions · {s.trades} trades</div>
              <div className={`value ${tone(s.net_pnl)}`}>{fmt.signedInr(s.net_pnl)}</div>
            </div>
            <div className="muted" style={{ marginBottom: 6 }}>
              {s.return_pct > 0 ? "+" : ""}{s.return_pct}% on {fmt.inr0(data.capital)}{data.since ? ` (equity on ${data.since})` : ""} · gross {fmt.signedInr(s.gross_pnl)} · charges {fmt.inr(s.fees)}
            </div>
          </div>
          <div className="grid tiles section">
            <Tile label="Win rate" value={fmt.pct(s.win_rate, 0)} note={`${s.long_trades} long · ${s.short_trades} short`} />
            <Tile label="Profit factor" value={s.profit_factor ?? "—"} note="Gross wins ÷ gross losses, after charges" />
            <Tile label="Average trade" value={fmt.signedInr(s.avg_trade)} className={tone(s.avg_trade)}
                  note={`Average R ${s.avg_r ?? "—"}`} />
            <Tile label="Max drawdown" value={fmt.inr(s.max_drawdown)} note={`Worst day ${fmt.signedInr(s.worst_day)}`} />
            <Tile label="Daily Sharpe (ann.)" value={s.daily_sharpe ?? "—"} note={`Best day ${fmt.signedInr(s.best_day)}`} />
          </div>

          <div className="card section">
            <h2>Equity</h2>
            <EquityChart baseline={data.capital}
                         points={data.daily.map((d) => ({ date: d.session_date, value: d.equity, net: d.net, trades: d.trades }))} />
          </div>
          <div className="card section">
            <h2>Net P&L by day</h2>
            <DailyPnlChart rows={data.daily.map((d) => ({ date: d.session_date, net: d.net, trades: d.trades }))} />
          </div>
          <div className="card section">
            <h2>Daily table</h2>
            <div className="table-wrap"><table>
              <thead><tr><th>Date</th><th className="num">Trades</th><th className="num">Winners</th>
                <th className="num">Gross</th><th className="num">Charges</th><th className="num">Net</th><th className="num">Equity</th></tr></thead>
              <tbody>{[...data.daily].reverse().map((d) => (
                <tr key={d.session_date}><td>{fmt.day(d.session_date)}</td><td className="num">{d.trades}</td>
                  <td className="num">{d.wins}</td><td className={`num ${tone(d.gross)}`}>{fmt.signedInr(d.gross)}</td>
                  <td className="num">{fmt.inr(d.fees)}</td><td className={`num ${tone(d.net)}`}><b>{fmt.signedInr(d.net)}</b></td>
                  <td className="num">{fmt.inr(d.equity)}</td></tr>
              ))}</tbody>
            </table></div>
          </div>
        </>
      )}
    </>
  );
}
