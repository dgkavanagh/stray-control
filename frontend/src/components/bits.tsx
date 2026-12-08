import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { KIND_LABEL, STATUS_HELP, STATUS_KIND, STATUS_LABEL, type Kind, type Status } from "../types";
import { Icon } from "./Icon";

export function KindPill({ kind, children }: { kind: Kind; children: ReactNode }) {
  return (
    <span className={`sc-pill sc-pill--${kind}`}>
      <Icon name={kind === "drifted" ? "drifted" : kind} size={12} />
      <span>{children}</span>
    </span>
  );
}

export function StatusBadge({ status }: { status: Status }) {
  return (
    <span title={STATUS_HELP[status]}>
      <KindPill kind={STATUS_KIND[status]}>{STATUS_LABEL[status]}</KindPill>
    </span>
  );
}

export function ErrorNote({ error }: { error: string | null }) {
  return error ? <Callout kind="error">{error}</Callout> : null;
}

export function Loading({ what }: { what: string }) {
  return <p className="sc-muted mono small" role="status">Reading {what}…</p>;
}

const CALLOUT_ICON = { note: "info", warn: "warn", ok: "synced", error: "error" } as const;

export function Callout({ kind, title, children }: { kind: keyof typeof CALLOUT_ICON; title?: string; children: ReactNode }) {
  return (
    <div className={`sc-callout sc-callout--${kind}`} role={kind === "error" ? "alert" : undefined}>
      <Icon name={CALLOUT_ICON[kind]} />
      <div>{title && <b>{title} </b>}{children}</div>
    </div>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="sc-empty">
      <h2 className="sc-h3">{title}</h2>
      {children && <p className="sc-muted">{children}</p>}
    </div>
  );
}

export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="field">
      <dt className="sc-eyebrow">{label}</dt>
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

/** Summary number for one state. Links to the explorer when given a destination and there is something to open. */
export function Tile({ kind, n, meta, to }: { kind: Kind; n: number; meta: string; to?: string }) {
  const inner = (
    <>
      <div className="sc-tile__label"><Icon name={kind} /><span>{KIND_LABEL[kind]}</span></div>
      <div className="sc-tile__num">{n.toLocaleString()}</div>
      <div className="sc-tile__meta">{meta}</div>
    </>
  );
  const cls = `sc-tile sc-tile--${kind}`;
  return to && n > 0 ? <Link to={to} className={`${cls} tile-link`}>{inner}</Link> : <div className={cls}>{inner}</div>;
}
