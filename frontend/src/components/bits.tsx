import type { ReactNode } from "react";
import { STATUS_LABEL, type Status } from "../types";

export function StatusBadge({ status }: { status: Status }) {
  return <span className={`badge s-${status}`}>{STATUS_LABEL[status]}</span>;
}

export function ErrorNote({ error }: { error: string | null }) {
  return error ? <p className="error" role="alert">{error}</p> : null;
}

export function Loading({ what }: { what: string }) {
  return <p className="muted">Loading {what}…</p>;
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="field">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

const UNITS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["day", 86_400_000],
  ["hour", 3_600_000],
  ["minute", 60_000],
];

export function ago(iso: string | null, now = Date.now()): string {
  if (!iso) return "never";
  const delta = new Date(iso).getTime() - now;
  const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  for (const [unit, ms] of UNITS) if (Math.abs(delta) >= ms) return rtf.format(Math.round(delta / ms), unit);
  return "just now";
}

export function When({ iso }: { iso: string | null }) {
  return <time dateTime={iso ?? undefined} title={iso ? new Date(iso).toLocaleString() : undefined}>{ago(iso)}</time>;
}

export function show(value: unknown): string {
  if (value === null || value === undefined) return "—";
  return typeof value === "string" ? value : JSON.stringify(value);
}
