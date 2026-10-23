"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { fmt } from "@/lib/api";

function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(640);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([entry]) => setWidth(Math.max(240, entry.contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, width];
}

/** ~4 round tick values covering [min, max]. */
function niceTicks(min: number, max: number, count = 4): number[] {
  if (min === max) {
    const pad = Math.abs(min) * 0.01 || 1;
    min -= pad;
    max += pad;
  }
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const ticks = [];
  for (let v = Math.floor(min / step) * step; v <= max + step * 0.5; v += step) ticks.push(+v.toFixed(6));
  return ticks;
}

/** Axis labels precise enough that neighbouring ticks never print the same text. */
const tickLabel = (ticks: number[]) => {
  const step = ticks.length > 1 ? Math.abs(ticks[1] - ticks[0]) : 1;
  if (step >= 1000 && ticks.every((t) => Math.abs(t) >= 1000)) return compact;
  const nf = new Intl.NumberFormat("en-IN", { maximumFractionDigits: step < 1 ? 2 : 0 });
  return (v: number) => `${v < 0 ? "−" : ""}₹${nf.format(Math.abs(v))}`;
};

const compact = (v: number) => {
  const a = Math.abs(v);
  const s = a >= 1e5 ? `${(a / 1e5).toFixed(a >= 1e6 ? 0 : 1)}L` : a >= 1e3 ? `${(a / 1e3).toFixed(a >= 1e4 ? 0 : 1)}K` : a.toFixed(0);
  return `${v < 0 ? "−" : ""}₹${s}`;
};

function Tooltip({ x, y, width, children }: { x: number; y: number; width: number; children: ReactNode }) {
  const left = Math.min(Math.max(x + 12, 0), width - 170);
  return (
    <div className="tooltip" style={{ left, top: Math.max(y - 10, 0) }}>
      {children}
    </div>
  );
}

const PAD = { top: 16, right: 76, bottom: 28, left: 64 };

export function EquityChart({ points, baseline, height = 240 }: {
  points: { date: string; value: number; net: number; trades: number }[];
  baseline: number;
  height?: number;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  if (!points.length) return null;
  const series = [{ date: "", value: baseline, net: 0, trades: 0 }, ...points];
  const values = series.map((p) => p.value);
  const ticks = niceTicks(Math.min(...values), Math.max(...values));
  const label = tickLabel(ticks);
  const y0 = ticks[0], y1 = ticks[ticks.length - 1];
  const iw = width - PAD.left - PAD.right, ih = height - PAD.top - PAD.bottom;
  const x = (i: number) => PAD.left + (series.length === 1 ? 0 : (i / (series.length - 1)) * iw);
  const y = (v: number) => PAD.top + (1 - (v - y0) / (y1 - y0 || 1)) * ih;
  const line = series.map((p, i) => `${i ? "L" : "M"}${x(i)},${y(p.value)}`).join("");
  const area = `${line}L${x(series.length - 1)},${y(y0)}L${x(0)},${y(y0)}Z`;
  const last = series[series.length - 1];
  const hp = hover != null ? series[hover] : null;

  const onMove = (e: React.PointerEvent<SVGRectElement>) => {
    const rect = (e.target as SVGRectElement).getBoundingClientRect();
    const px = e.clientX - rect.left;
    const i = Math.round((px / rect.width) * (series.length - 1));
    setHover(Math.max(1, Math.min(series.length - 1, i)));
  };

  return (
    <div className="chart" ref={ref}>
      <svg viewBox={`0 0 ${width} ${height}`} height={height} role="img"
           aria-label={`Equity curve from ${fmt.inr0(baseline)} to ${fmt.inr0(last.value)}`}>
        {ticks.map((t) => (
          <g key={t}>
            <line className="gridline" x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} />
            <text className="tick" x={PAD.left - 8} y={y(t)} dy="0.32em" textAnchor="end">{label(t)}</text>
          </g>
        ))}
        <line className="baseline" x1={PAD.left} x2={width - PAD.right} y1={y(baseline)} y2={y(baseline)} />
        <path d={area} fill="var(--accent-wash)" />
        <path d={line} fill="none" stroke="var(--accent)" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        <circle cx={x(series.length - 1)} cy={y(last.value)} r={4} fill="var(--accent)" stroke="var(--surface)" strokeWidth={2} />
        <text className="endlabel" x={x(series.length - 1) + 8} y={y(last.value)} dy="0.32em">{fmt.inr0(last.value)}</text>
        <text className="tick" x={x(1)} y={height - 8} textAnchor="start">{fmt.day(series[1]?.date)}</text>
        {series.length > 2 ? (
          <text className="tick" x={x(series.length - 1)} y={height - 8} textAnchor="end">{fmt.day(last.date)}</text>
        ) : null}
        {hp && hover != null ? (
          <g pointerEvents="none">
            <line className="baseline" x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + ih} />
            <circle cx={x(hover)} cy={y(hp.value)} r={4} fill="var(--accent)" stroke="var(--surface)" strokeWidth={2} />
          </g>
        ) : null}
        <rect x={PAD.left} y={PAD.top} width={iw} height={ih} fill="transparent"
              onPointerMove={onMove} onPointerLeave={() => setHover(null)} />
      </svg>
      {hp && hover != null ? (
        <Tooltip x={x(hover)} y={y(hp.value)} width={width}>
          <div className="t">{fmt.day(hp.date)}</div>
          <div>Equity <b>{fmt.inr(hp.value)}</b></div>
          <div>Day {fmt.signedInr(hp.net)} · {hp.trades} trades</div>
        </Tooltip>
      ) : null}
    </div>
  );
}

/** Columns from a zero baseline; gains in the blue pole, losses in the red pole, sign also shown by direction. */
export function DailyPnlChart({ rows, height = 220 }: {
  rows: { date: string; net: number; trades: number }[];
  height?: number;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  if (!rows.length) return null;
  const ticks = niceTicks(Math.min(0, ...rows.map((r) => r.net)), Math.max(0, ...rows.map((r) => r.net)));
  const label = tickLabel(ticks);
  const y0 = ticks[0], y1 = ticks[ticks.length - 1];
  const pad = { ...PAD, right: 16 };
  const iw = width - pad.left - pad.right, ih = height - pad.top - pad.bottom;
  const band = iw / rows.length;
  const barW = Math.max(2, Math.min(24, band - 2));
  const y = (v: number) => pad.top + (1 - (v - y0) / (y1 - y0 || 1)) * ih;
  const zero = y(0);

  const column = (i: number, v: number) => {
    const cx = pad.left + band * i + band / 2;
    const x0 = cx - barW / 2, x1 = cx + barW / 2;
    const end = y(v);
    const h = Math.abs(end - zero);
    const r = Math.min(4, barW / 2, h);
    if (h < 0.5) return `M${x0},${zero}h${barW}`;
    // Rounded at the data end, square at the baseline.
    return v >= 0
      ? `M${x0},${zero}V${end + r}Q${x0},${end} ${x0 + r},${end}H${x1 - r}Q${x1},${end} ${x1},${end + r}V${zero}Z`
      : `M${x0},${zero}V${end - r}Q${x0},${end} ${x0 + r},${end}H${x1 - r}Q${x1},${end} ${x1},${end - r}V${zero}Z`;
  };
  const hr = hover != null ? rows[hover] : null;

  return (
    <div className="chart" ref={ref}>
      <svg viewBox={`0 0 ${width} ${height}`} height={height} role="img" aria-label="Net P&L by day">
        {ticks.map((t) => (
          <g key={t}>
            <line className="gridline" x1={pad.left} x2={width - pad.right} y1={y(t)} y2={y(t)} />
            <text className="tick" x={pad.left - 8} y={y(t)} dy="0.32em" textAnchor="end">{label(t)}</text>
          </g>
        ))}
        {rows.map((r, i) => (
          <path key={r.date} d={column(i, r.net)} fill={r.net >= 0 ? "var(--pos)" : "var(--neg)"}
                opacity={hover == null || hover === i ? 1 : 0.55} />
        ))}
        <line className="baseline" x1={pad.left} x2={width - pad.right} y1={zero} y2={zero} />
        <text className="tick" x={pad.left + band / 2} y={height - 8} textAnchor="start">{fmt.day(rows[0].date)}</text>
        {rows.length > 1 ? (
          <text className="tick" x={pad.left + band * (rows.length - 0.5)} y={height - 8} textAnchor="end">
            {fmt.day(rows[rows.length - 1].date)}
          </text>
        ) : null}
        {rows.map((r, i) => (
          <rect key={`hit-${r.date}`} x={pad.left + band * i} y={pad.top} width={band} height={ih} fill="transparent"
                onPointerEnter={() => setHover(i)} onPointerLeave={() => setHover(null)} />
        ))}
      </svg>
      {hr && hover != null ? (
        <Tooltip x={pad.left + band * hover + band / 2} y={y(Math.max(hr.net, 0))} width={width}>
          <div className="t">{fmt.day(hr.date)}</div>
          <div>Net <b>{fmt.signedInr(hr.net)}</b></div>
          <div>{hr.trades} trades</div>
        </Tooltip>
      ) : null}
    </div>
  );
}
