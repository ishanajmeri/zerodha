"use client";

import Link from "next/link";
import { useRun } from "@/components/Header";
import { Empty, ErrorNote, Meter, Status, Tile, type StatusTone } from "@/components/ui";
import { BACKEND_PUBLIC_URL, fmt, tone, usePoll } from "@/lib/api";
import type { Overview, RiskEvent, RunStatus, SignalRow, Trade, TraderProcess } from "@/lib/types";
import { OrderWinsCard } from "./OrderWins";
import { ScreenerToday } from "./ScreenerToday";
import { TradesTable } from "./Trades";

const PROCESS: Record<string, { tone: StatusTone; label: string }> = {
  running: { tone: "good", label: "Trading" },
  warming_up: { tone: "good", label: "Warming up" },
  before_open: { tone: "idle", label: "Waiting for market open" },
  market_closed: { tone: "idle", label: "Sleeping, market closed" },
  building_pool: { tone: "good", label: "Building the stock pool" },
  waiting_for_pool: { tone: "good", label: "Waiting for the stock pool" },
  waiting_for_login: { tone: "warning", label: "Waiting for Kite login" },
  stopped: { tone: "warning", label: "Stopped" },
  crashed: { tone: "critical", label: "Crashed" },
};

const SEVERITY: StatusTone[] = ["idle", "good", "warning", "serious", "critical"];

function processStatus(p: TraderProcess | null, marketOpen: boolean): { tone: StatusTone; label: string } {
  if (!p) return { tone: marketOpen ? "critical" : "idle", label: "Trader never started" };
  if (p.age_s > 90 && p.status !== "stopped") return { tone: "critical", label: "Trader not responding" };
  return PROCESS[p.status] ?? { tone: "idle", label: p.status };
}

/** One trader process per strategy: the hero shows the most severe of their states. */
function tradersStatus(o: Overview): { tone: StatusTone; label: string } {
  const procs = o.trader_processes?.length ? o.trader_processes : [o.trader_process];
  const states = procs.map((p) => processStatus(p, o.market.open));
  return states.reduce((worst, s) => (SEVERITY.indexOf(s.tone) > SEVERITY.indexOf(worst.tone) ? s : worst));
}

function engineStatus(o: Overview, live: boolean): { tone: StatusTone; label: string } {
  const r = o.run;
  if (live) return tradersStatus(o);
  if (!r) return { tone: "idle", label: "No run" };
  return { tone: r.status === "completed" ? "good" : "warning", label: `Replay ${r.status}` };
}

export function OverviewView() {
  const run = useRun();
  const { data: o, error } = usePoll<Overview>("/paper/overview", { run }, 5_000);
  const day = o?.session_date;
  const { data: trades } = usePoll<Trade[]>("/paper/trades", { run, from: day, to: day }, 10_000);
  const { data: signals } = usePoll<SignalRow[]>("/paper/signals", { run, date: day, limit: "8" }, 10_000);
  const { data: risks } = usePoll<RiskEvent[]>("/paper/risk-events", { run, limit: "8" }, 10_000);

  if (!o) return <><ErrorNote error={error} />{error ? null : <p className="muted">Loading…</p>}</>;

  const live = run === "live";
  const status = engineStatus(o, live);
  const proc = o.trader_process;
  const lossUsed = Math.max(0, -o.today.net) / o.limits.max_daily_loss;
  const r = o.run;
  const liveRuns: RunStatus[] = o.strategy_runs?.length ? o.strategy_runs : r ? [r] : [];
  const traders: TraderProcess[] = o.trader_processes?.length ? o.trader_processes : proc ? [proc] : [];
  const staleRuns = liveRuns.filter((x) => x.data_ok === false && x.status === "running");
  const perStrategyRisk = o.strategy_limits?.length > 1
    ? o.strategy_limits.map((s) => `${s.strategy_key} ${fmt.inr0(s.risk_per_trade)}`).join(" · ")
    : `Risk per trade ${fmt.inr0(o.limits.risk_per_trade)}`;

  return (
    <>
      <ErrorNote error={error} />
      {live && !o.kite.configured ? (
        <div className="banner"><Status tone="warning">Kite API key not set</Status>
          <span className="muted">Add KITE_API_KEY and KITE_API_SECRET to .env, then restart the stack.</span></div>
      ) : live && !o.kite.logged_in ? (
        <div className="banner"><Status tone="warning">Kite login needed today</Status>
          <a href={`${BACKEND_PUBLIC_URL}/auth/kite/login`} target="_blank" rel="noreferrer">Log in to Kite →</a>
          <span className="muted">Sessions expire at 06:00 IST every day.</span></div>
      ) : null}
      {live && staleRuns.length ? (
        <div className="banner critical"><Status tone="critical">Market data stale</Status>
          <span className="muted">{staleRuns.map((x) => x.strategy_key).join(", ")}: new entries are blocked until ticks resume.</span></div>
      ) : null}

      <div className="card hero">
        <div>
          <div className="label">{live ? "Today's net P&L" : "Session net P&L"} · {fmt.day(o.session_date)}</div>
          <div className={`value ${tone(o.today.net)}`}>{fmt.signedInr(o.today.net)}</div>
        </div>
        <div className="muted" style={{ marginBottom: 6 }}>
          Gross {fmt.signedInr(o.today.gross)} · Charges {fmt.inr(o.today.fees)}
          {o.open_positions.length ? <> · Unrealized <span className={tone(o.today.unrealized)}>{fmt.signedInr(o.today.unrealized)}</span></> : null}
        </div>
        <div className="spacer" />
        <div style={{ marginBottom: 6 }}><Status tone={status.tone}>{status.label}</Status></div>
      </div>

      <div className="grid tiles section">
        <Tile label="Trades today" value={`${o.today.trades} / ${o.limits.max_trades_per_day}`}
              note={o.today.trades === 0 ? "Idle is fine: no forced trades" : `${o.today.wins} of ${o.today.closed} closed in profit`}>
          <Meter fraction={o.today.trades / o.limits.max_trades_per_day} warnAt={2} dangerAt={2} label="Trades used" />
        </Tile>
        <Tile label="Daily loss limit used" value={fmt.pct(lossUsed, 0)}
              note={`${fmt.inr0(Math.max(0, -o.today.net))} of ${fmt.inr0(o.limits.max_daily_loss)}`}>
          <Meter fraction={lossUsed} label="Daily loss limit used" />
        </Tile>
        <Tile label="Open positions" value={`${o.open_positions.length} / ${o.limits.max_open_positions}`}
              note={perStrategyRisk} />
        {o.account ? (
          <Tile label="Account equity (paper)" value={fmt.inr0(o.account.equity)}
                note={<>{fmt.inr0(o.account.start_capital)} on {o.account.since} · <span className={tone(o.account.net)}>{fmt.signedInr(o.account.net)}</span> since · today's sizes ×{o.account.scale_today.toFixed(2)} ({fmt.inr0(o.account.equity_today_open)})</>} />
        ) : (
          <Tile label="Capital (simulated)" value={fmt.inr0(o.limits.capital)} note={`Mode: ${o.execution_mode}`} />
        )}
      </div>

      <div className="grid two section">
        <div className="card">
          <h2>Open positions</h2>
          {o.open_positions.length ? (
            <div className="table-wrap"><table>
              <thead><tr><th>Symbol</th><th>Strategy</th><th>Side</th><th className="num">Qty</th><th className="num">Entry</th>
                <th className="num">Stop</th><th className="num">Target</th><th className="num">LTP</th><th className="num">Unrealized</th></tr></thead>
              <tbody>{o.open_positions.map((p) => (
                <tr key={p.id}><td>{p.symbol}</td><td className="muted">{p.strategy_key ?? "—"}</td><td><span className="pill">{p.side}</span></td>
                  <td className="num">{p.qty}</td><td className="num">{fmt.num(p.entry)}</td><td className="num">{fmt.num(p.stop)}</td>
                  <td className="num">{fmt.num(p.target)}</td><td className="num">{fmt.num(p.last)}</td>
                  <td className={`num ${tone(p.unrealized)}`}>{fmt.signedInr(p.unrealized)}</td></tr>
              ))}</tbody>
            </table></div>
          ) : <Empty>No open positions</Empty>}
        </div>

        <div className="card">
          <h2>{live && traders.length > 1 ? "Traders" : "Trader"}</h2>
          {live && traders.length > 1 ? (
            <dl className="kv">
              {traders.map((p) => {
                const s = processStatus(p, o.market.open);
                const key = p.detail?.strategy as string | undefined;
                const lr = liveRuns.find((x) => x.strategy_key === key);
                return (
                  <div key={p.service} style={{ display: "contents" }}>
                    <dt>{key ?? p.service}</dt>
                    <dd><Status tone={s.tone}>{s.label}</Status>
                      {p.detail?.until ? <span className="muted"> · until {fmt.dateTime(p.detail.until)}</span> : null}
                      <span className="muted"> · seen {Math.round(p.age_s)}s ago</span>
                      {lr && lr.status === "running" ? <span className="muted"> · data {lr.data_ok == null ? "—"
                        : lr.data_ok ? "fresh" : "stale"}{lr.feed_error ? ` (${lr.feed_error})` : ""}</span> : null}
                      {lr ? <div className="muted">Last run {lr.status} · started {fmt.dateTime(lr.started_at)} · {lr.symbols.length} stocks</div> : null}
                    </dd>
                  </div>
                );
              })}
              <dt>Kite session</dt><dd>{o.kite.logged_in ? `${o.kite.user_id} until ${fmt.dateTime(o.kite.expires_at)}` : "Not logged in"}</dd>
              <dt>Market</dt><dd>{o.market.open ? "Open" : o.market.trading_day === false ? "Holiday / weekend" : "Closed"}</dd>
            </dl>
          ) : r ? (
            <dl className="kv">
              {live ? <>
                <dt>Process</dt><dd><Status tone={status.tone}>{status.label}</Status>
                  {proc?.detail?.until ? <span className="muted"> · until {fmt.dateTime(proc.detail.until)}</span> : null}
                  {proc ? <span className="muted"> · seen {Math.round(proc.age_s)}s ago</span> : null}</dd>
              </> : null}
              <dt>{live ? "Last run" : "Status"}</dt><dd>{r.status} <span className="muted">· started {fmt.dateTime(r.started_at)}</span></dd>
              <dt>Strategy</dt><dd>{r.strategy_key} <span className="muted">{JSON.stringify(r.params)}</span></dd>
              <dt>Universe</dt><dd>{r.symbols.join(", ")} <span className="muted">({r.timeframe})</span></dd>
              {live && r.status === "running" ? <>
                <dt>Heartbeat</dt><dd>{r.heartbeat_age_s == null ? "—" : `${Math.round(r.heartbeat_age_s)}s ago`}</dd>
                <dt>Market data</dt><dd>{r.data_ok == null ? "—" : r.data_ok
                  ? <Status tone="good">Fresh{r.max_tick_age_s != null ? ` · oldest tick ${Math.round(r.max_tick_age_s)}s` : ""}</Status>
                  : <Status tone="critical">Stale</Status>}{r.feed_error ? <span className="muted"> · {r.feed_error}</span> : null}</dd>
              </> : null}
              {live ? <>
                <dt>Kite session</dt><dd>{o.kite.logged_in ? `${o.kite.user_id} until ${fmt.dateTime(o.kite.expires_at)}` : "Not logged in"}</dd>
                <dt>Market</dt><dd>{o.market.open ? "Open" : o.market.trading_day === false ? "Holiday / weekend" : "Closed"}</dd>
              </> : null}
            </dl>
          ) : live && proc ? (
            <dl className="kv">
              <dt>Process</dt><dd><Status tone={status.tone}>{status.label}</Status>
                {proc.detail?.until ? <span className="muted"> · until {fmt.dateTime(proc.detail.until)}</span> : null}
                <span className="muted"> · seen {Math.round(proc.age_s)}s ago</span></dd>
              <dt>Runs</dt><dd className="muted">No trading sessions yet</dd>
            </dl>
          ) : <Empty>The trader hasn&apos;t started yet. Start it with <code>docker compose up -d trader</code>.</Empty>}
        </div>
      </div>

      <ScreenerToday run={run} day={o.session_date} live={live} />

      <OrderWinsCard run={run} day={live ? undefined : o.session_date} />

      <div className="card section">
        <h2>{live ? "Today's trades" : "Trades this session"}</h2>
        <TradesTable trades={trades ?? []} compact />
      </div>

      <div className="grid two section">
        <div className="card">
          <h2>Latest signals <Link className="muted" style={{ fontWeight: 400, fontSize: 13 }} href={`/signals${run === "live" ? "" : `?run=${run}`}`}>all →</Link></h2>
          {signals?.length ? (
            <div className="table-wrap"><table>
              <thead><tr><th>Time</th><th>Symbol</th><th>Side</th><th>Status</th><th>Reason</th></tr></thead>
              <tbody>{signals.map((s) => (
                <tr key={s.id}><td>{fmt.time(s.created_at)}</td><td>{s.symbol}</td><td>{s.side}</td>
                  <td><span className="pill">{s.status}</span></td><td className="muted">{s.decision_reason ?? ""}</td></tr>
              ))}</tbody>
            </table></div>
          ) : <Empty>No signals {live ? "today" : "in this run"}</Empty>}
        </div>
        <div className="card">
          <h2>Risk events</h2>
          {risks?.length ? (
            <div className="table-wrap"><table>
              <thead><tr><th>Time</th><th>Severity</th><th>Message</th></tr></thead>
              <tbody>{risks.map((e) => (
                <tr key={e.id}><td>{fmt.dateTime(e.created_at)}</td>
                  <td><Status tone={e.severity === "critical" ? "critical" : e.severity === "warning" ? "warning" : "idle"}>{e.severity}</Status></td>
                  <td style={{ whiteSpace: "normal" }}>{e.message}</td></tr>
              ))}</tbody>
            </table></div>
          ) : <Empty>No risk events</Empty>}
        </div>
      </div>
    </>
  );
}
