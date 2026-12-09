import { useEffect, useRef } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { query, useApi } from "../api";
import { Callout, Empty, ErrorNote, Loading, StatusBadge, When } from "../components/bits";
import { Icon } from "../components/Icon";
import {
  DRIFT_STATUSES,
  STATUS_HELP,
  STATUS_KIND,
  STATUS_LABEL,
  TYPE_LABEL,
  type FindingSummary,
  type Page,
  type RemediationRow,
  type ResourceType,
  type ScanSummary,
  type Status,
} from "../types";

const PAGE = 100;

export default function Explorer() {
  const { tenant = "" } = useParams();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const statuses = params.getAll("status");
  const types = params.getAll("type");
  const q = params.get("q") ?? "";
  const showAll = params.get("all") === "1";
  const offset = Number(params.get("offset") ?? 0);
  const scanParam = params.get("scan");

  const history = useApi<Page<ScanSummary>>(`/api/tenants/${encodeURIComponent(tenant)}/scans?limit=50`);
  const scans = history.data?.items ?? [];
  const changes = useApi<RemediationRow[]>(`/api/tenants/${encodeURIComponent(tenant)}/remediations`);
  const completed = scans.filter((s) => s.status === "completed");
  const scan = completed.find((s) => String(s.id) === scanParam) ?? completed[0];

  const findings = useApi<Page<FindingSummary>>(
    scan
      ? `/api/scans/${scan.id}/findings${query({
          status: statuses,
          resource_type: types,
          q,
          drift_only: !showAll && statuses.length === 0,
          limit: PAGE,
          offset,
        })}`
      : null,
  );

  function update(change: (p: URLSearchParams) => void) {
    const next = new URLSearchParams(params);
    change(next);
    next.delete("offset");
    setParams(next, { replace: true });
  }
  const toggle = (key: string, value: string) =>
    update((p) => {
      const current = p.getAll(key);
      p.delete(key);
      (current.includes(value) ? current.filter((v) => v !== value) : [...current, value]).forEach((v) => p.append(key, v));
    });

  const searchRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (e.key !== "/" || e.metaKey || e.ctrlKey || el?.matches("input, select, textarea")) return;
      e.preventDefault();
      searchRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const filtered = statuses.length > 0 || types.length > 0 || q !== "";
  const total = findings.data?.total ?? 0;

  return (
    <>
      <header className="page-head">
        <div>
          <div className="sc-eyebrow mono">{tenant}</div>
          <h1 className="sc-h1">Drift explorer</h1>
          {scan && (
            <p className="sc-muted summary">
              <Icon name="clock" />
              <span>
                Scan from <When iso={scan.finished_at} />.
                {scan.repo_commit && <> Repo <code>{scan.repo_commit.slice(0, 8)}</code>.</>}
                {scan.repo_dirty && <span className="sc-fg--drifted"> Uncommitted changes in the repo.</span>}
                {!scan.assignments_checked && " Blueprint assignments not checked."}
              </span>
            </p>
          )}
        </div>
        <span className="spacer" />
        {completed.length > 0 && scan && (
          <label className="sc-field scan-pick">
            <span className="sc-label">Scan</span>
            <select className="sc-input" value={scan.id} onChange={(e) => update((p) => p.set("scan", e.target.value))}>
              {completed.map((s, i) => (
                <option key={s.id} value={s.id}>
                  {new Date(s.started_at).toLocaleString()}{i === 0 ? " (latest)" : ""}
                </option>
              ))}
            </select>
          </label>
        )}
      </header>
      <ErrorNote error={history.error ?? findings.error} />
      {history.loading && !history.data && <Loading what="scans" />}
      {history.data && !scan && (
        <Empty title="No completed scans yet">
          <Link to="/" className="sc-link">Run one from the dashboard</Link>.
        </Empty>
      )}

      {scan && (
        <>
          {scan.errors.length > 0 && (
            <Callout kind="warn" title="Some items could not be read.">
              Results may be incomplete.
              <details>
                <summary>{scan.errors.length} read error{scan.errors.length === 1 ? "" : "s"}</summary>
                <ul className="errlist">{scan.errors.map((e, i) => <li key={i} className="mono small">{e}</li>)}</ul>
              </details>
            </Callout>
          )}

          <div className="filters">
            <div className="sc-search">
              <label htmlFor="q" className="sr-only">Search name or ID</label>
              <Icon name="search" />
              <input id="q" ref={searchRef} className="sc-input" type="search" placeholder="Search name or ID" value={q} onChange={(e) => update((p) => (e.target.value ? p.set("q", e.target.value) : p.delete("q")))} />
              <span className="sc-kbd" aria-hidden="true">/</span>
            </div>
            <div className="chips" role="group" aria-label="Filter by status">
              {(["in_sync", ...DRIFT_STATUSES] as Status[]).map((s) => {
                const n = scan.counts[s] ?? 0;
                const on = statuses.includes(s);
                return (
                  <button
                    key={s}
                    type="button"
                    title={STATUS_HELP[s]}
                    className={`sc-pill sc-pill--${STATUS_KIND[s]} filter${on ? " on" : ""}`}
                    aria-pressed={on}
                    disabled={!n && !on}
                    onClick={() => toggle("status", s)}
                  >
                    <Icon name={STATUS_KIND[s]} size={12} />
                    <span>{STATUS_LABEL[s]}</span>
                    <b className="mono">{n}</b>
                  </button>
                );
              })}
            </div>
            <div className="chips" role="group" aria-label="Filter by type">
              {(Object.keys(TYPE_LABEL) as ResourceType[]).map((t) => (
                <button key={t} type="button" className="sc-btn sc-btn--secondary sc-btn--sm toggle" aria-pressed={types.includes(t)} onClick={() => toggle("type", t)}>
                  {TYPE_LABEL[t]}
                </button>
              ))}
            </div>
            <label className="sc-check">
              <input type="checkbox" checked={showAll || statuses.includes("in_sync")} disabled={statuses.length > 0} onChange={(e) => update((p) => (e.target.checked ? p.set("all", "1") : p.delete("all")))} />
              Include in-sync
            </label>
            {(filtered || showAll) && (
              <button type="button" className="sc-btn sc-btn--ghost sc-btn--sm" onClick={() => setParams(scanParam ? { scan: scanParam } : {}, { replace: true })}>
                <Icon name="x" size={12} />Clear
              </button>
            )}
          </div>

          {findings.loading && !findings.data && <Loading what="findings" />}
          {findings.data && findings.data.items.length === 0 && (
            filtered ? (
              <Empty title="Nothing matches these filters">Clear a filter to see more.</Empty>
            ) : (
              <Empty title="No drift found">Everything matches the repo in this scan.</Empty>
            )
          )}
          {findings.data && findings.data.items.length > 0 && (
            <div className="sc-card sc-card--flush">
              <div className="sc-tablewrap">
                <table className="sc-table">
                  <thead>
                    <tr><th>Item</th><th>Type</th><th>Kind</th><th className="num">Changes</th><th>Changed in tenant</th></tr>
                  </thead>
                  <tbody>
                    {findings.data.items.map((f) => (
                      <tr key={f.id} tabIndex={0} className="click" onClick={() => navigate(`/findings/${f.id}`)} onKeyDown={(e) => e.key === "Enter" && navigate(`/findings/${f.id}`)}>
                        <td>
                          <Link to={`/findings/${f.id}`} onClick={(e) => e.stopPropagation()}>{f.name}</Link>
                          <span className="sub id">{f.repo_path ?? f.item_id}</span>
                        </td>
                        <td>{TYPE_LABEL[f.resource_type]}</td>
                        <td><StatusBadge status={f.status} /></td>
                        <td className="num">{f.diff_count || ""}</td>
                        <td><When iso={f.live_updated_at} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          {changes.data && <ChangeLog rows={changes.data} />}
          {total > PAGE && (
            <div className="pager">
              <button type="button" className="sc-btn sc-btn--secondary sc-btn--sm" disabled={offset === 0} onClick={() => setParams(withOffset(params, Math.max(0, offset - PAGE)), { replace: true })}>Previous</button>
              <span className="sc-muted mono small">{offset + 1}–{Math.min(total, offset + PAGE)} of {total}</span>
              <button type="button" className="sc-btn sc-btn--secondary sc-btn--sm" disabled={offset + PAGE >= total} onClick={() => setParams(withOffset(params, offset + PAGE), { replace: true })}>Next</button>
            </div>
          )}
        </>
      )}
    </>
  );
}

function ChangeLog({ rows }: { rows: RemediationRow[] }) {
  if (rows.length === 0) return null;
  return (
    <section>
      <h2 className="sc-h3">Changes made from here</h2>
      <div className="sc-card sc-card--flush">
        <div className="sc-tablewrap">
          <table className="sc-table">
            <thead><tr><th>When</th><th>Who</th><th>Item</th><th>Action</th><th>Result</th></tr></thead>
            <tbody>
              {rows.slice(0, 10).map((r) => (
                <tr key={r.id}>
                  <td><When iso={r.started_at} /></td>
                  <td>{r.principal}</td>
                  <td className="id">{TYPE_LABEL[r.resource_type]} {r.item_id}</td>
                  <td>{r.action}</td>
                  <td>{r.status}{r.exit_code !== null && r.exit_code !== 0 ? ` (exit ${r.exit_code})` : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

function withOffset(params: URLSearchParams, offset: number) {
  const next = new URLSearchParams(params);
  next.set("offset", String(offset));
  return next;
}
