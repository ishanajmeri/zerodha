"use client";

import { useCallback, useEffect, useRef, useState } from "react";

export async function getJSON<T>(path: string, params?: Record<string, string | undefined>): Promise<T> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params ?? {})) if (v) qs.set(k, v);
  const res = await fetch(`/api${path}${qs.size ? `?${qs}` : ""}`, { cache: "no-store" });
  if (!res.ok) {
    const body = await res.text();
    throw new Error(`${res.status} ${body.slice(0, 200)}`);
  }
  return res.json() as Promise<T>;
}

/** Fetch now and every `intervalMs` (0 = once). Keeps the last good data while refreshing. */
export function usePoll<T>(path: string, params: Record<string, string | undefined>, intervalMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const key = JSON.stringify([path, params]);
  const alive = useRef(true);

  const load = useCallback(async () => {
    try {
      const d = await getJSON<T>(path, params);
      if (!alive.current) return;
      setData(d);
      setError(null);
      setUpdatedAt(new Date());
    } catch (e) {
      if (alive.current) setError(e instanceof Error ? e.message : String(e));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  useEffect(() => {
    alive.current = true;
    setData(null);
    load();
    if (!intervalMs) return () => { alive.current = false; };
    const id = setInterval(load, intervalMs);
    return () => {
      alive.current = false;
      clearInterval(id);
    };
  }, [load, intervalMs]);

  return { data, error, updatedAt, reload: load };
}

const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 });
const inr0 = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 });
const num = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 2 });

export const fmt = {
  inr: (v: number | string | null | undefined) => (v == null ? "—" : inr.format(Number(v))),
  inr0: (v: number | string | null | undefined) => (v == null ? "—" : inr0.format(Number(v))),
  signedInr: (v: number | string | null | undefined) => {
    if (v == null) return "—";
    const n = Number(v);
    return `${n > 0 ? "+" : n < 0 ? "−" : ""}${inr.format(Math.abs(n))}`;
  },
  num: (v: number | string | null | undefined) => (v == null ? "—" : num.format(Number(v))),
  pct: (v: number | null | undefined, digits = 1) => (v == null ? "—" : `${(v * 100).toFixed(digits)}%`),
  time: (v: string | null | undefined) =>
    v ? new Date(v).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }) : "—",
  dateTime: (v: string | null | undefined) =>
    v ? new Date(v).toLocaleString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", hour12: false }) : "—",
  day: (v: string | null | undefined) =>
    v ? new Date(`${v}T00:00:00+05:30`).toLocaleDateString("en-IN", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric" }) : "—",
};

export const tone = (v: number | string | null | undefined) =>
  v == null ? "" : Number(v) > 0 ? "up" : Number(v) < 0 ? "down" : "";

export const BACKEND_PUBLIC_URL = process.env.NEXT_PUBLIC_BACKEND_URL || "http://127.0.0.1:8000";
