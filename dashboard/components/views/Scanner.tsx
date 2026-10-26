"use client";

import { useState } from "react";
import { Empty, ErrorNote, Status, Tile, type StatusTone } from "@/components/ui";
import { fmt, usePoll } from "@/lib/api";
import type { ScanHit, ScanLatest, ScanPoints, ScanRow } from "@/lib/types";

const POINTS: { key: keyof ScanPoints; short: string; label: string; max: number }[] = [
  { key: "vwap_prev_close", short: "VWAP/PC", label: "Below VWAP and previous close", max: 25 },
  { key: "breakdown", short: "Break", label: "Breakdown below the opening range", max: 25 },
  { key: "rvol", short: "RVOL", label: "High relative volume", max: 20 },
  { key: "sector_market", short: "Mkt/Sect", label: "Weak market and sector", max: 15 },
  { key: "spread_liquidity", short: "Spr/Liq", label: "Tight spread and good liquidity", max: 15 },
];

const pctFrom = (a: ScanRow["price"], b: ScanRow["price"]) =>
  a == null || b == null || Number(b) === 0 ? null : (Number(a) - Number(b)) / Number(b);

const signedPct = (v: ScanRow["sector_chg_pct"]) => (v == null ? "—" : `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(2)}%`);

function statusTone(s: string | undefined): StatusTone {
  if (s === "running") return "good";
  if (s === "crashed" || s === "failed") return "critical";
  if (s === "building_pool" || s === "waiting_for_login") return "warning";
  return "idle";
}

function Pts({ v, max }: { v: number | undefined; max: number }) {
  if (v == null) return <span className="muted">—</span>;
  return <span className={v >= max ? "" : v === 0 ? "muted" : ""}>{v % 1 ? v.toFixed(1) : v}</span>;
}

export function ScannerView() {
  const [day, setDay] = useState("");
  const { data, error } = usePoll<ScanLatest>("/scanner/latest", { date: day, limit: "150" }, 15_000);
  const { data: hits } = usePoll<{ date: string | null; rows: ScanHit[] }>("/scanner/hits", { date: day }, 30_000);
  const r = data?.rules;
  const st = data?.status;

  return (
    <>
      <h1>Breakdown scanner</h1>
      <p className="sub">
        Liquid NSE stocks on Zerodha&apos;s MIS list, scored every 5 minutes from 09:30 out of 100 for how bearish they
        look. A hit scores at least {r?.min_score ?? "…"}, has a 5m candle closing below the first{" "}
        {r?.opening_range_minutes ?? "…"} minutes&apos; low, and offers at least 1:{r?.min_reward_risk ?? "…"} reward/risk
        after costs with the stop above that candle. The scanner never trades.
      </p>
      <ErrorNote error={error} />
      <div className="filters">
        <label>Session <input type="date" value={day} onChange={(e) => setDay(e.target.value)} /></label>
      </div>
      <div className="grid tiles">
        <Tile label="Scanner" value={<Status tone={statusTone(st?.status)}>{st?.status?.replaceAll("_", " ") ?? "not started"}</Status>}
          note={st ? `updated ${fmt.time(st.updated_at)}` : "start it with: docker compose up -d scanner"} />
        <Tile label="Latest scan" value={data?.scan_at ? fmt.time(data.scan_at).slice(0, 5) : "—"}
          note={data?.scan_at ? fmt.day(data.scan_at.slice(0, 10)) : "no scans yet"} />
        <Tile label="Stocks scanned" value={data?.stocks ?? "—"} />
        <Tile label="Hits in latest scan" value={data?.hits ?? "—"} className={data?.hits ? "down" : ""} />
      </div>

      <div className="card section">
        <h2>Latest scan</h2>
        <p className="muted">Hits first, then every stock scoring 50 or more, highest score first.</p>
        {data?.rows.length ? (
          <div className="table-wrap"><table>
            <thead><tr>
              <th>Symbol</th><th></th><th className="num">Score</th>
              {POINTS.map((p) => <th key={p.key} className="num" title={`${p.label} (max ${p.max})`}>{p.short}</th>)}
              <th className="num">Price</th><th className="num">Day</th><th className="num">RVOL</th>
              <th className="num">Stop</th><th className="num">Target</th><th className="num">R:R</th>
              <th className="num">Qty</th><th>Industry</th><th className="num">Sector</th>
            </tr></thead>
            <tbody>{data.rows.map((s) => (
              <tr key={s.symbol}>
                <td>{s.symbol}</td>
                <td>{s.passed ? <span className="pill">{s.fresh ? "new hit" : "hit"}</span> : null}</td>
                <td className="num"><strong>{fmt.num(s.score)}</strong></td>
                {POINTS.map((p) => <td key={p.key} className="num"><Pts v={s.points?.[p.key]} max={p.max} /></td>)}
                <td className="num">{fmt.num(s.price)}</td>
                <td className="num down">{fmt.pct(pctFrom(s.price, s.prev_close), 2)}</td>
                <td className="num">{fmt.num(s.rvol)}×</td>
                <td className="num">{s.checks.closed_below_support ? fmt.num(s.stop) : "—"}</td>
                <td className="num">{s.checks.closed_below_support ? fmt.num(s.target) : "—"}</td>
                <td className="num">{s.reward_risk == null ? "—" : `1:${fmt.num(s.reward_risk)}`}</td>
                <td className="num">{s.qty ?? "—"}</td>
                <td className="muted">{s.industry ?? "—"}</td>
                <td className="num">{signedPct(s.sector_chg_pct)}</td>
              </tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>{data ? (data.scan_at ? "No stock scored 50 or more in this scan" : "No scans yet") : "Loading…"}</Empty>}
      </div>

      <div className="card section">
        <h2>Hits {hits?.date ? `on ${fmt.day(hits.date)}` : "today"}</h2>
        {hits?.rows.length ? (
          <div className="table-wrap"><table>
            <thead><tr><th>Symbol</th><th>First hit</th><th>Last hit</th><th className="num">Scans</th>
              <th className="num">Score</th><th className="num">Price</th><th className="num">Stop</th>
              <th className="num">Target</th><th className="num">R:R</th><th className="num">Qty</th></tr></thead>
            <tbody>{hits.rows.map((h) => (
              <tr key={h.symbol}><td>{h.symbol}</td><td>{fmt.time(h.first_at).slice(0, 5)}</td>
                <td>{fmt.time(h.last_at).slice(0, 5)}</td><td className="num">{h.scans}</td>
                <td className="num">{fmt.num(h.score)}</td>
                <td className="num">{fmt.num(h.price)}</td><td className="num">{fmt.num(h.stop)}</td>
                <td className="num">{fmt.num(h.target)}</td><td className="num">1:{fmt.num(h.reward_risk)}</td>
                <td className="num">{h.qty ?? "—"}</td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>{hits ? "No hits" : "Loading…"}</Empty>}
      </div>
    </>
  );
}
