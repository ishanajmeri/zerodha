"use client";

import Link from "next/link";
import { EquityChart } from "@/components/charts";
import { Empty, ErrorNote, Tile } from "@/components/ui";
import { fmt, tone, usePoll } from "@/lib/api";
import type { Backtest } from "@/lib/types";

type BtTrade = {
  session_date: string; symbol: string | null; side: string; qty: number; entry_time: string; entry_price: string;
  exit_time: string; exit_price: string; exit_reason: string; gross_pnl: string; fees: string; net_pnl: string;
};

export function BacktestDetailView({ id }: { id: string }) {
  const { data, error } = usePoll<Backtest & { trades: BtTrade[] }>(`/backtests/${id}`, {}, 0);
  if (!data) return <><ErrorNote error={error} />{error ? null : <p className="muted">Loading…</p>}</>;
  const m = data.metrics;
  const capital = Number(data.initial_capital);
  const byDay = new Map<string, { net: number; trades: number }>();
  for (const t of data.trades) {
    const d = byDay.get(t.session_date) ?? { net: 0, trades: 0 };
    d.net += Number(t.net_pnl);
    d.trades += 1;
    byDay.set(t.session_date, d);
  }
  let equity = capital;
  const points = [...byDay.entries()].sort(([a], [b]) => a.localeCompare(b))
    .map(([date, d]) => ({ date, value: (equity += d.net), net: d.net, trades: d.trades }));

  return (
    <>
      <p><Link href="/backtests">← Backtests</Link></p>
      <h1>{data.strategy_key} v{data.strategy_version}</h1>
      <p className="sub">{fmt.day(data.start_date)} – {fmt.day(data.end_date)} · <code>{JSON.stringify(data.parameters)}</code></p>
      <div className="grid tiles">
        <Tile label="Net P&L" value={fmt.signedInr(m.net_pnl)} className={tone(m.net_pnl)} note={`Charges ${fmt.inr(m.fees)}`} />
        <Tile label="Trades" value={m.trades} note={`${m.trades_per_day} per day over ${m.sessions} sessions`} />
        <Tile label="Win rate" value={fmt.pct(m.win_rate, 0)} note={`Profit factor ${m.profit_factor ?? "—"}`} />
        <Tile label="Max drawdown" value={fmt.inr(m.max_drawdown)} note={`Average R ${m.avg_r ?? "—"}`} />
      </div>
      {points.length ? (
        <div className="card section"><h2>Equity</h2><EquityChart baseline={capital} points={points} /></div>
      ) : null}
      <div className="card section">
        <h2>Trades</h2>
        {data.trades.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Date</th><th>Symbol</th><th>Side</th><th className="num">Qty</th><th>Entry</th><th className="num">Entry ₹</th>
              <th>Exit</th><th className="num">Exit ₹</th><th>Reason</th><th className="num">Charges</th><th className="num">Net</th></tr></thead>
            <tbody>{data.trades.map((t, i) => (
              <tr key={i}><td>{fmt.day(t.session_date)}</td><td>{t.symbol ?? "—"}</td><td>{t.side}</td><td className="num">{t.qty}</td>
                <td>{fmt.time(t.entry_time)}</td><td className="num">{fmt.num(t.entry_price)}</td><td>{fmt.time(t.exit_time)}</td>
                <td className="num">{fmt.num(t.exit_price)}</td><td>{t.exit_reason}</td><td className="num">{fmt.inr(t.fees)}</td>
                <td className={`num ${tone(t.net_pnl)}`}>{fmt.signedInr(t.net_pnl)}</td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>No trades</Empty>}
      </div>
    </>
  );
}
