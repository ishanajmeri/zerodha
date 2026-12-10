"use client";

import { Empty, Status, type StatusTone } from "@/components/ui";
import { fmt, tone, usePoll } from "@/lib/api";
import { exitLabel, reasonLabel } from "@/lib/labels";
import type { OrderWin, OrderWins } from "@/lib/types";
import { tradingViewUrl } from "./Positions";

const STATUS: Record<OrderWins["status"], { tone: StatusTone; label: string }> = {
  complete: { tone: "good", label: "List received" },
  waiting: { tone: "idle", label: "Waiting for the list (read just after 09:15)" },
  unavailable: { tone: "warning", label: "NSE could not be read" },
  not_running: { tone: "idle", label: "order_fade not running this session" },
};

/** Why an order-win stock was not picked, from the checks the trader stored at 09:20. */
function screenerNote(a: OrderWin): string {
  if (a.in_pool === false) return "not in today's pool";
  if (!a.checks) return "—";
  if (a.checks.failed.length) return `failed: ${a.checks.failed.join(", ")}`;
  return "passed, a bigger gap was picked";
}

/** What the order_fade trader saw today: the overnight order wins from NSE, the screener's pick and its trade. */
export function OrderWinsCard({ run, day }: { run: string; day?: string }) {
  const { data } = usePoll<OrderWins>("/paper/order-wins", { run, date: day }, 30_000);
  if (!data || (data.status === "not_running" && !data.announced.length)) return null;
  const st = STATUS[data.status];
  const sig = data.signal;
  const pick = data.selection?.symbols[0];
  const gap = sig?.rationale?.gap_pct as number | undefined;

  return (
    <div className="card section">
      <div className="filters">
        <h2>Order wins · order_fade</h2>
        <div className="spacer" />
        <Status tone={st.tone}>{st.label}</Status>
        {data.fetched_at ? <span className="muted">at {fmt.time(data.fetched_at)}</span> : null}
      </div>
      <p className="muted" style={{ marginTop: 0 }}>
        Stocks that announced an order win on NSE between the last close and {fmt.day(data.session_date)}&apos;s
        open. At 09:20 the trader shorts the biggest gap-up among them (1%+ gap, 2.5× usual volume, in the pool).
        {data.status === "unavailable" ? <> No list after the open{data.announced.length
          ? ": the list from before the open was used." : ", so no trade today."}</> : null}
      </p>

      {data.selection ? (
        <div style={{ marginBottom: 12 }}>
          <strong>Screener: </strong>
          {pick ? <>picked {pick}{gap != null ? <span className="muted"> (gap +{gap.toFixed(2)}%)</span> : null}</>
            : <span className="muted">none qualified{data.selection.reason ? ` (${data.selection.reason})` : ""}</span>}
          {sig ? (
            <span> · {sig.status === "executed"
              ? sig.exit_reason
                ? <>{exitLabel(sig.exit_reason)} at {fmt.num(sig.exit_price)} · <span className={tone(sig.net_pnl)}>{fmt.signedInr(sig.net_pnl)}</span></>
                : <>short at {fmt.num(sig.entry_price)}{sig.position_status === "open" ? ", in position" : ""}</>
              : sig.status === "approved" ? <span className="muted">waiting for the entry fill</span>
                : <span className="muted">{sig.status}: {reasonLabel(sig.decision_reason)}</span>}</span>
          ) : null}
        </div>
      ) : null}

      {data.announced.length ? (
        <div className="table-wrap"><table>
          <thead><tr><th>Symbol</th><th>Announced</th><th>In pool</th><th className="num">Gap</th>
            <th className="num">Volume vs usual</th><th>Screener</th></tr></thead>
          <tbody>{data.announced.map((a) => (
            <tr key={a.symbol}>
              <td style={{ whiteSpace: "nowrap" }}>{a.symbol}
                <a className="chart-btn" href={tradingViewUrl(a.symbol)} target="_blank" rel="noopener noreferrer"
                  title={`Open ${a.symbol} chart on TradingView`}>Chart ↗</a></td>
              <td>{a.announced_at ? fmt.dateTime(a.announced_at) : "—"}</td>
              <td className={a.in_pool === false ? "muted" : ""}>{a.in_pool == null ? "—" : a.in_pool ? "Yes" : "No"}</td>
              <td className={`num ${tone(a.checks?.gap_pct)}`}>{a.checks?.gap_pct != null ? `${a.checks.gap_pct > 0 ? "+" : ""}${a.checks.gap_pct.toFixed(2)}%` : "—"}</td>
              <td className="num">{a.checks?.rvol != null ? `${a.checks.rvol.toFixed(2)}×` : "—"}</td>
              <td style={{ whiteSpace: "normal" }}>{a.picked ? <span className="pill">picked</span>
                : <span className="muted">{screenerNote(a)}</span>}</td>
            </tr>
          ))}</tbody>
        </table></div>
      ) : data.status === "complete" ? <Empty>No order wins announced overnight: no trade today</Empty> : null}
    </div>
  );
}
