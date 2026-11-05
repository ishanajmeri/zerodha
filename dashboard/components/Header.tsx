"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { usePoll, fmt } from "@/lib/api";
import type { Run } from "@/lib/types";

const LINKS = [
  { href: "/", label: "Overview" },
  { href: "/performance", label: "Performance" },
  { href: "/positions", label: "Positions" },
  { href: "/trades", label: "Trades" },
  { href: "/signals", label: "Signals & risk" },
  { href: "/scanner", label: "Scanner" },
  { href: "/backtests", label: "Backtests" },
];

// Pages that don't depend on the selected paper run.
const RUN_FREE = new Set(["/backtests", "/scanner", "/positions"]);

export function useRun(): string {
  return useSearchParams().get("run") || "live";
}

export function Header() {
  const pathname = usePathname();
  const router = useRouter();
  const params = useSearchParams();
  const run = params.get("run") || "live";
  const { data: runs } = usePoll<Run[]>("/paper/runs", {}, 30_000);
  const replays = (runs ?? []).filter((r) => r.kind === "replay");
  const suffix = run === "live" ? "" : `?run=${run}`;

  const choose = (value: string) => {
    const next = new URLSearchParams(params);
    if (value === "live") next.delete("run");
    else next.set("run", value);
    router.replace(`${pathname}${next.size ? `?${next}` : ""}`);
  };

  return (
    <header className="topbar">
      <div className="brand">
        Intraday bot <span className="mode">Paper</span>
      </div>
      <nav className="nav">
        {LINKS.map((l) => {
          const active = l.href === "/" ? pathname === "/" : pathname.startsWith(l.href);
          return (
            <Link key={l.href} href={`${l.href}${RUN_FREE.has(l.href) ? "" : suffix}`} className={active ? "active" : ""}>
              {l.label}
            </Link>
          );
        })}
      </nav>
      <div className="spacer" />
      {[...RUN_FREE].some((p) => pathname.startsWith(p)) ? null : (
        <label className="muted" style={{ display: "flex", gap: 8, alignItems: "center" }}>
          Showing
          <select value={run} onChange={(e) => choose(e.target.value)} aria-label="Select paper run">
            <option value="live">Live-data paper trading</option>
            {replays.map((r) => (
              <option key={r.id} value={r.id}>
                Replay {fmt.day(r.replay_date)} · {r.strategy_key} · {r.trades} trades
              </option>
            ))}
          </select>
        </label>
      )}
    </header>
  );
}
