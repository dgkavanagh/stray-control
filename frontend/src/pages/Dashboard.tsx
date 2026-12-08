import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, post, query, useApi } from "../api";
import { ErrorNote, Loading, When } from "../components/bits";
import { DRIFT_STATUSES, STATUS_LABEL, type Page, type ScanSummary, type TenantSummary } from "../types";

export default function Dashboard() {
  // Poll quickly while any scan is running, slowly otherwise.
  const [fast, setFast] = useState(false);
  const tenants = useApi<TenantSummary[]>("/api/tenants", fast ? 1500 : 30_000);
  const list = tenants.data;
  const anyScanning = list?.some((t) => t.scanning) ?? false;
  useEffect(() => setFast(anyScanning), [anyScanning]);

  return (
    <>
      <h1>Tenants</h1>
      <ErrorNote error={tenants.error} />
      {!list && <Loading what="tenants" />}
      {list?.length === 0 && (
        <p className="empty">No tenants configured. Add one under <code>tenants:</code> in strayctl.yaml and restart.</p>
      )}
      <div className="cards">
        {list?.map((tenant) => <TenantCard key={tenant.name} tenant={tenant} onChange={tenants.reload} />)}
      </div>
    </>
  );
}

function TenantCard({ tenant, onChange }: { tenant: TenantSummary; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const done = tenant.latest_completed_scan;
  const latest = tenant.latest_scan;
  const scanning = tenant.scanning || busy;
  const drift = done ? DRIFT_STATUSES.reduce((n, s) => n + (done.counts[s] ?? 0), 0) : 0;
  const total = done ? Object.values(done.counts).reduce((a, b) => a + (b ?? 0), 0) : 0;

  async function scan() {
    setBusy(true);
    setError(null);
    try {
      await post(`/api/tenants/${encodeURIComponent(tenant.name)}/scans`);
      onChange();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>
          <Link to={`/tenants/${encodeURIComponent(tenant.name)}`}>{tenant.name}</Link>
        </h2>
        <span className="tag">{tenant.environment}</span>
        <span className="tag">{tenant.approval === "direct" ? "direct" : "pull request"}</span>
        <span className="spacer" />
        <button onClick={scan} disabled={scanning}>{scanning ? "Scanning…" : "Scan now"}</button>
      </div>
      <ErrorNote error={error} />

      {!done && !scanning && <p className="muted">Not scanned yet.</p>}
      {done && (
        <>
          <p className={drift ? "verdict bad" : "verdict good"}>
            {drift ? `${drift} item${drift === 1 ? "" : "s"} out of sync` : "Everything in sync"}
            <span className="muted small"> of {total} checked</span>
          </p>
          <div className="chips">
            {DRIFT_STATUSES.filter((s) => done.counts[s]).map((s) => (
              <Link key={s} className={`badge s-${s}`} to={`/tenants/${encodeURIComponent(tenant.name)}?status=${s}`}>
                {done.counts[s]} {STATUS_LABEL[s].toLowerCase()}
              </Link>
            ))}
          </div>
          <p className="muted small">
            Scanned <When iso={done.finished_at} />
            {done.repo_commit && <> · repo <code>{done.repo_commit.slice(0, 8)}</code></>}
            {done.repo_dirty && <span className="warn"> (uncommitted changes)</span>}
          </p>
          {done.errors.length > 0 && <p className="warn small">{done.errors.length} read error(s) in this scan: results may be incomplete.</p>}
        </>
      )}
      {latest?.status === "failed" && <p className="error">Last scan failed: {latest.errors[0]}</p>}
      <Trend tenant={tenant.name} refresh={latest?.id} />
    </section>
  );
}

/** Drift per recent scan, oldest to newest. */
function Trend({ tenant, refresh }: { tenant: string; refresh: number | undefined }) {
  const history = useApi<Page<ScanSummary>>(`/api/tenants/${encodeURIComponent(tenant)}/scans${query({ limit: 20, r: refresh })}`);
  const scans = (history.data?.items ?? []).filter((s) => s.status === "completed").reverse();
  if (scans.length < 2) return null;
  const counts = scans.map((s) => DRIFT_STATUSES.reduce((n, k) => n + (s.counts[k] ?? 0), 0));
  const max = Math.max(1, ...counts);
  return (
    <div className="trend" role="img" aria-label={`Items out of sync in the last ${scans.length} scans: ${counts.join(", ")}`}>
      {counts.map((c, i) => (
        <span key={scans[i]?.id} className={c ? "bar bad" : "bar good"} style={{ height: `${Math.max(8, (c / max) * 100)}%` }} title={`${c} out of sync`} />
      ))}
    </div>
  );
}
