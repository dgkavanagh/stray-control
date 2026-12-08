import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { query, useApi } from "../api";
import { ErrorNote, Loading, StatusBadge, When } from "../components/bits";
import {
  DRIFT_STATUSES,
  STATUS_LABEL,
  TYPE_LABEL,
  type FindingSummary,
  type Page,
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

  const filtered = statuses.length > 0 || types.length > 0 || q !== "";
  const total = findings.data?.total ?? 0;

  return (
    <>
      <p className="crumbs"><Link to="/">Tenants</Link> / {tenant}</p>
      <div className="row">
        <h1>Drift explorer</h1>
        <span className="spacer" />
        {completed.length > 0 && scan && (
          <label className="inline">
            Scan{" "}
            <select value={scan.id} onChange={(e) => update((p) => p.set("scan", e.target.value))}>
              {completed.map((s, i) => (
                <option key={s.id} value={s.id}>
                  {new Date(s.started_at).toLocaleString()}{i === 0 ? " (latest)" : ""}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <ErrorNote error={history.error ?? findings.error} />
      {history.loading && <Loading what="scans" />}
      {history.data && !scan && <p className="empty">No completed scans for this tenant yet. <Link to="/">Run one from the dashboard.</Link></p>}

      {scan && (
        <>
          <p className="muted small">
            Scan from <When iso={scan.finished_at} />
            {scan.repo_commit && <> · repo <code>{scan.repo_commit.slice(0, 8)}</code></>}
            {scan.repo_dirty && <span className="warn"> (uncommitted changes)</span>}
            {!scan.assignments_checked && " · Blueprint assignments not checked"}
          </p>
          {scan.errors.length > 0 && (
            <details className="warn-box"><summary>{scan.errors.length} read error(s): results may be incomplete</summary>
              <ul>{scan.errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
            </details>
          )}

          <div className="filters">
            <div className="chips" aria-label="Filter by status">
              {(["in_sync", ...DRIFT_STATUSES] as Status[]).map((s) => {
                const n = scan.counts[s] ?? 0;
                const on = statuses.includes(s);
                return (
                  <button key={s} className={`chip s-${s}${on ? " on" : ""}`} aria-pressed={on} disabled={!n && !on} onClick={() => toggle("status", s)}>
                    {STATUS_LABEL[s]} <b>{n}</b>
                  </button>
                );
              })}
            </div>
            <div className="chips" aria-label="Filter by type">
              {(Object.keys(TYPE_LABEL) as ResourceType[]).map((t) => (
                <button key={t} className={`chip${types.includes(t) ? " on" : ""}`} aria-pressed={types.includes(t)} onClick={() => toggle("type", t)}>
                  {TYPE_LABEL[t]}
                </button>
              ))}
            </div>
            <input type="search" placeholder="Search name or ID" value={q} onChange={(e) => update((p) => (e.target.value ? p.set("q", e.target.value) : p.delete("q")))} />
            <label className="inline">
              <input type="checkbox" checked={showAll || statuses.includes("in_sync")} disabled={statuses.length > 0} onChange={(e) => update((p) => (e.target.checked ? p.set("all", "1") : p.delete("all")))} />
              Include in-sync
            </label>
            {(filtered || showAll) && <button className="link" onClick={() => setParams(scanParam ? { scan: scanParam } : {}, { replace: true })}>Clear</button>}
          </div>

          {findings.loading && !findings.data && <Loading what="findings" />}
          {findings.data && findings.data.items.length === 0 && (
            <p className="empty">{filtered ? "Nothing matches these filters." : "Nothing is out of sync in this scan."}</p>
          )}
          {findings.data && findings.data.items.length > 0 && (
            <table className="table">
              <thead>
                <tr><th>Status</th><th>Type</th><th>Name</th><th>Repo path</th><th className="num">Changes</th><th>Changed live</th></tr>
              </thead>
              <tbody>
                {findings.data.items.map((f) => (
                  <tr key={f.id} tabIndex={0} className="click" onClick={() => navigate(`/findings/${f.id}`)} onKeyDown={(e) => e.key === "Enter" && navigate(`/findings/${f.id}`)}>
                    <td><StatusBadge status={f.status} /></td>
                    <td>{TYPE_LABEL[f.resource_type]}</td>
                    <td><Link to={`/findings/${f.id}`} onClick={(e) => e.stopPropagation()}>{f.name}</Link></td>
                    <td className="mono small">{f.repo_path ?? "—"}</td>
                    <td className="num">{f.diff_count || ""}</td>
                    <td className="small"><When iso={f.live_updated_at} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {total > PAGE && (
            <div className="row pager">
              <button disabled={offset === 0} onClick={() => setParams(withOffset(params, Math.max(0, offset - PAGE)), { replace: true })}>Previous</button>
              <span className="muted small">{offset + 1}–{Math.min(total, offset + PAGE)} of {total}</span>
              <button disabled={offset + PAGE >= total} onClick={() => setParams(withOffset(params, offset + PAGE), { replace: true })}>Next</button>
            </div>
          )}
        </>
      )}
    </>
  );
}

function withOffset(params: URLSearchParams, offset: number) {
  const next = new URLSearchParams(params);
  next.set("offset", String(offset));
  return next;
}
