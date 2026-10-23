import type { ReactNode } from "react";

export type StatusTone = "good" | "warning" | "serious" | "critical" | "idle";

const ICON: Record<StatusTone, string> = { good: "●", warning: "▲", serious: "▲", critical: "■", idle: "○" };

/** Status always pairs color with an icon shape and a text label. */
export function Status({ tone, children }: { tone: StatusTone; children: ReactNode }) {
  return (
    <span className={`status ${tone}`}>
      <span aria-hidden className="icon">{ICON[tone]}</span>
      {children}
    </span>
  );
}

export function Tile({ label, value, note, className, children }: {
  label: string; value: ReactNode; note?: ReactNode; className?: string; children?: ReactNode;
}) {
  return (
    <div className="card tile">
      <div className="label">{label}</div>
      <div className={`value ${className ?? ""}`}>{value}</div>
      {note ? <div className="note">{note}</div> : null}
      {children}
    </div>
  );
}

export function Meter({ fraction, warnAt = 0.6, dangerAt = 0.9, label }: {
  fraction: number; warnAt?: number; dangerAt?: number; label: string;
}) {
  const f = Math.max(0, Math.min(1, fraction));
  const cls = f >= dangerAt ? "danger" : f >= warnAt ? "warn" : "";
  return (
    <div className={`meter ${cls}`} role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(f * 100)}>
      <div style={{ width: `${f * 100}%` }} />
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <div className="banner critical">
      <Status tone="critical">Backend unreachable</Status>
      <span className="muted">{error}</span>
    </div>
  );
}
