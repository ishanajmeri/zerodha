"use client";

import Link from "next/link";
import { Empty, ErrorNote } from "@/components/ui";
import { fmt, tone, usePoll } from "@/lib/api";
import type { Backtest } from "@/lib/types";

export function BacktestsView() {
  const { data, error } = usePoll<Backtest[]>("/backtests", {}, 0);
  return (
    <>
      <h1>Backtests</h1>
      <p className="sub">Saved with <code>python -m app.cli backtest … --save</code>. Use walk-forward out-of-sample results to choose what to paper trade.</p>
      <ErrorNote error={error} />
      <div className="card">
        {data?.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Created</th><th>Strategy</th><th>Period</th><th className="num">Trades</th>
              <th className="num">Win rate</th><th className="num">Profit factor</th><th className="num">Charges</th>
              <th className="num">Net</th><th className="num">Max DD</th></tr></thead>
            <tbody>{data.map((b) => (
              <tr key={b.id}>
                <td><Link href={`/backtests/${b.id}`}>{fmt.dateTime(b.created_at)}</Link></td>
                <td>{b.strategy_key} <span className="muted">v{b.strategy_version}</span></td>
                <td>{fmt.day(b.start_date)} – {fmt.day(b.end_date)}</td>
                <td className="num">{b.metrics.trades}</td>
                <td className="num">{fmt.pct(b.metrics.win_rate, 0)}</td>
                <td className="num">{b.metrics.profit_factor ?? "—"}</td>
                <td className="num">{fmt.inr(b.metrics.fees)}</td>
                <td className={`num ${tone(b.metrics.net_pnl)}`}><b>{fmt.signedInr(b.metrics.net_pnl)}</b></td>
                <td className="num">{fmt.inr(b.metrics.max_drawdown)}</td>
              </tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>{data ? "No saved backtests" : "Loading…"}</Empty>}
      </div>
    </>
  );
}
