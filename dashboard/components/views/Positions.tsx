"use client";

import { useState } from "react";
import { DAY_P50_HEADER_TITLE, DayP50 } from "@/components/DayP50";
import { Empty, ErrorNote } from "@/components/ui";
import { fmt, tone, usePoll } from "@/lib/api";
import type { LivePosition, LivePositions, ManualExit } from "@/lib/types";

const LIMIT_BAND_PCT = 20; // same rule as the API: further than this from the last price is almost surely a typo

/** TradingView writes NSE symbols with "&" and "-" as "_" (M&M → NSE:M_M, BAJAJ-AUTO → NSE:BAJAJ_AUTO). */
export function tradingViewUrl(symbol: string): string {
  return `https://www.tradingview.com/chart/?symbol=${encodeURIComponent(`NSE:${symbol.toUpperCase().replace(/[^A-Z0-9]/g, "_")}`)}`;
}

async function call(id: string, method: "POST" | "DELETE", limit?: number): Promise<void> {
  const res = await fetch(`/api/paper/positions/${id}/exit`, {
    method,
    headers: limit == null ? undefined : { "Content-Type": "application/json" },
    body: limit == null ? undefined : JSON.stringify({ limit_price: limit }),
  });
  if (res.ok) return;
  let detail = "";
  try {
    const body = await res.json();
    detail = typeof body.detail === "string" ? body.detail : "Invalid limit price";
  } catch {
    detail = (await res.text()).slice(0, 120);
  }
  throw new Error(res.status === 404 && !detail ? "Already closed" : detail || `Error ${res.status}`);
}

/** Empty = market. Otherwise the reason the limit is invalid, or the parsed limit. */
export function parseLimit(text: string, p: Pick<LivePosition, "last" | "tick_size">): { limit?: number; error?: string } {
  const t = text.trim();
  if (!t) return {};
  if (!/^\d+(\.\d+)?$/.test(t)) return { error: "Enter a price like 1234.50" };
  const limit = Number(t);
  if (!(limit > 0)) return { error: "Limit must be above 0" };
  const tick = p.tick_size || 0.05;
  if (Math.abs(limit / tick - Math.round(limit / tick)) > 1e-6) return { error: `Must be a multiple of ₹${tick}` };
  if (p.last == null) return { error: "No live price yet; try again in a few seconds" };
  if (Math.abs(limit / p.last - 1) * 100 > LIMIT_BAND_PCT) return { error: `More than ${LIMIT_BAND_PCT}% from last ₹${p.last}` };
  return { limit };
}

function ExitControls({ p, onDone }: { p: LivePosition; onDone: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { limit, error: invalid } = parseLimit(text, p);
  const pending = p.exit_status === "pending";
  const order = p.side === "long" ? "sell" : "buy";

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setText("");
      onDone();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const submit = () => {
    const pnl = p.unrealized == null ? "" : ` (unrealized now ${fmt.signedInr(p.unrealized)})`;
    let msg: string;
    if (limit == null) {
      msg = `Exit ${p.side} ${p.qty} ${p.symbol} at market now${pnl}?`;
    } else {
      const marketable = p.last != null && (p.side === "long" ? p.last >= limit : p.last <= limit);
      msg = `${pending ? "Change the limit to" : "Place a limit"} ${order} of ${p.qty} ${p.symbol} at ₹${limit}${pnl}?` +
        (marketable ? `\n\nThe last price ₹${p.last} is already ${p.side === "long" ? "at or above" : "at or below"} your limit, so it will fill right away at about ₹${p.last}.`
          : `\n\nIt stays Pending until the price ${p.side === "long" ? "rises" : "falls"} to ₹${limit}. The trader's own stop, target or 15:15 exit still applies meanwhile.`);
    }
    if (window.confirm(msg)) run(() => call(p.id, "POST", limit));
  };

  if (p.exit_status === "exiting") return <span className="muted">—</span>;
  return (
    <div style={{ display: "flex", gap: 6, alignItems: "flex-start", justifyContent: "flex-end" }}>
      <div>
        <input
          className={`limit ${invalid ? "invalid" : ""}`}
          inputMode="decimal"
          placeholder={pending ? String(p.exit_limit_price) : "Market"}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !invalid && !busy && (text || !pending)) submit(); }}
          aria-label={`Limit price for ${p.symbol}`}
          title={`Blank = market. A limit ${order} fills when the price ${p.side === "long" ? "reaches or rises above" : "reaches or falls below"} it.`}
          disabled={busy}
        />
        {invalid || error ? <div className="down" style={{ fontSize: 12, maxWidth: 180, textAlign: "left" }}>{invalid ?? error}</div> : null}
      </div>
      {pending ? (
        <>
          <button onClick={submit} disabled={busy || !text || !!invalid}>Modify</button>
          <button onClick={() => window.confirm(`Cancel the pending limit exit for ${p.symbol}?`) && run(() => call(p.id, "DELETE"))} disabled={busy}>Cancel</button>
        </>
      ) : (
        <button className="danger" onClick={submit} disabled={busy || !!invalid}>{busy ? "Sending…" : limit == null ? "Exit" : "Exit @ limit"}</button>
      )}
    </div>
  );
}

function Status({ p }: { p: LivePosition }) {
  if (p.exit_status === "pending") {
    return <span className="pill pending" title={`Placed ${fmt.time(p.exit_requested_at)}`}>Pending @ {fmt.num(p.exit_limit_price)}</span>;
  }
  if (p.exit_status === "exiting") return <span className="pill pending" title={`Requested ${fmt.time(p.exit_requested_at)}`}>Exiting at market…</span>;
  return <span className="muted">Open</span>;
}

function ManualExits({ exits }: { exits: ManualExit[] }) {
  if (!exits.length) return null;
  return (
    <div className="card" style={{ marginTop: 16 }}>
      <h2>Today&apos;s manual exits</h2>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Strategy</th><th>Symbol</th><th>Side</th><th className="num">Qty</th><th>Requested</th>
              <th className="num">Limit ₹</th><th>Closed</th><th className="num">Exit ₹</th><th className="num">Net</th><th>Status</th>
            </tr>
          </thead>
          <tbody>
            {exits.map((e) => (
              <tr key={e.id}>
                <td className="muted">{e.strategy_key}</td>
                <td>{e.symbol}</td>
                <td><span className="pill">{e.side}</span></td>
                <td className="num">{e.qty}</td>
                <td>{fmt.time(e.exit_requested_at)}</td>
                <td className="num">{e.exit_limit_price == null ? "Market" : fmt.num(e.exit_limit_price)}</td>
                <td>{fmt.time(e.closed_at)}</td>
                <td className="num">{fmt.num(e.exit_price)}</td>
                <td className={`num ${tone(e.net_pnl)}`}>{fmt.signedInr(e.net_pnl)}</td>
                <td>
                  {e.exit_status === "success" ? <span className="pill success">Success</span>
                    : <span className="pill" title="The trader closed the position before your exit filled">Closed by {REASON_LABEL[e.exit_reason ?? ""] ?? e.exit_reason}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

const REASON_LABEL: Record<string, string> = { stop: "stop", target: "target", time_exit: "time exit", stale_session: "stale session" };

export function PositionsView() {
  const { data, error, updatedAt, reload } = usePoll<LivePositions>("/paper/positions", {}, 5_000);
  const rows = data?.positions ?? [];
  const unrealized = rows.reduce((s, p) => s + Number(p.unrealized ?? 0), 0);
  const realized = data?.realized_today_total ?? 0;
  const byTrader = Object.entries(data?.realized_today ?? {});

  return (
    <>
      <h1>Open positions</h1>
      <p className="sub">
        Live paper positions across all traders, refreshed every 5 seconds. Leave Limit blank and Exit closes a position at
        market within a few seconds. Enter a limit and it stays Pending until the price reaches it (a long sells at
        or above it, a short buys at or below it), then shows as Success under today&apos;s manual exits.
        Realized today = net P&amp;L of the trades each trader has already closed today.
      </p>
      <ErrorNote error={error} />
      <div className="filters">
        <span className="muted">
          {rows.length} open · realized today <b className={tone(realized)}>{fmt.signedInr(realized)}</b>
          {" "}+ unrealized <b className={tone(unrealized)}>{fmt.signedInr(unrealized)}</b>
          {" "}= day <b className={tone(realized + unrealized)}>{fmt.signedInr(realized + unrealized)}</b>
        </span>
        <div className="spacer" />
        <span className="muted">{updatedAt ? `Updated ${fmt.time(updatedAt.toISOString())}` : ""}</span>
      </div>
      {byTrader.length ? (
        <p className="muted" style={{ margin: "0 0 12px" }}>
          Realized today by trader:{" "}
          {byTrader.map(([k, v], i) => (
            <span key={k}>{i ? " · " : ""}{k} <b className={tone(v)}>{fmt.signedInr(v)}</b></span>
          ))}
        </p>
      ) : null}
      <div className="card">
        {!data ? <p className="muted">Loading…</p> : !rows.length ? <Empty>No open positions</Empty> : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Strategy</th><th>Symbol</th><th>Side</th><th className="num">Qty</th>
                  <th>Entry</th><th className="num">Entry ₹</th><th className="num">Stop ₹</th><th className="num">Target ₹</th>
                  <th className="num" title={DAY_P50_HEADER_TITLE}>Day P50 ₹</th>
                  <th className="num">Last ₹</th><th className="num">Unrealized</th><th className="num">R</th>
                  <th className="num" title="Net P&L of the trades this position's trader has closed today">Realized today</th>
                  <th>Status</th><th className="num" title="Blank = exit at market">Limit ₹ / exit</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((p) => (
                  <tr key={p.id}>
                    <td className="muted">{p.strategy_key}</td>
                    <td style={{ whiteSpace: "nowrap" }}>
                      {p.symbol}
                      <a className="chart-btn" href={tradingViewUrl(p.symbol)} target="_blank" rel="noopener noreferrer"
                        title={`Open ${p.symbol} chart on TradingView`}>Chart ↗</a>
                    </td>
                    <td><span className="pill">{p.side}</span></td>
                    <td className="num">{p.qty}</td>
                    <td>{fmt.time(p.opened_at)}</td>
                    <td className="num">{fmt.num(p.entry)}</td>
                    <td className="num">{fmt.num(p.stop)}</td>
                    <td className="num">{fmt.num(p.target)}</td>
                    <td className="num"><DayP50 side={p.side} entry={p.entry} range={p.day_range} /></td>
                    <td className="num" title={p.price_at ? `As of ${fmt.time(p.price_at)}` : undefined}>{fmt.num(p.last)}</td>
                    <td className={`num ${tone(p.unrealized)}`}><b>{fmt.signedInr(p.unrealized)}</b></td>
                    <td className={`num ${tone(p.r_multiple)}`}>{p.r_multiple == null ? "—" : p.r_multiple.toFixed(2)}</td>
                    <td className={`num ${tone(p.strategy_realized_today)}`}>{fmt.signedInr(p.strategy_realized_today)}</td>
                    <td><Status p={p} /></td>
                    <td className="num"><ExitControls p={p} onDone={reload} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <ManualExits exits={data?.exits_today ?? []} />
    </>
  );
}
