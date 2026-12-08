import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, post, query, useApi } from "../api";
import { Callout, Empty, ErrorNote, Loading, Tile, When } from "../components/bits";
import { Icon } from "../components/Icon";
import { KIND_STATUSES, kindCounts, type Kind, type Page, type ScanSummary, type TenantSummary } from "../types";

const TILES: { kind: Kind; meta: (n: number, total: number) => string }[] = [
  { kind: "synced", meta: (_, total) => `of ${total.toLocaleString()} items` },
  { kind: "drifted", meta: (n, total) => `${total ? ((n / total) * 100).toFixed(1) : "0.0"}% of items` },
  { kind: "added", meta: () => "in tenant, not in repo" },
  { kind: "removed", meta: () => "in repo, missing in tenant" },
  { kind: "changed", meta: () => "value differs" },
  { kind: "unknown", meta: () => "could not be read" },
];

const link = (tenant: string, kind: Kind) =>
  `/tenants/${encodeURIComponent(tenant)}?${KIND_STATUSES[kind].map((s) => `status=${s}`).join("&")}`;

export default function Dashboard() {
  // Poll quickly while any scan is running, slowly otherwise.
  const [fast, setFast] = useState(false);
  const tenants = useApi<TenantSummary[]>("/api/tenants", fast ? 1500 : 30_000);
  const list = tenants.data;
  const anyScanning = list?.some((t) => t.scanning) ?? false;
  useEffect(() => setFast(anyScanning), [anyScanning]);

  return (
    <>
      <header className="page-head">
        <div>
          <div className="sc-eyebrow">All tenants</div>
          <h1 className="sc-h1">Drift overview</h1>
        </div>
      </header>
      <ErrorNote error={tenants.error} />
      {!list && !tenants.error && <Loading what="tenants" />}
      {list?.length === 0 && <Empty title="No tenants configured">Add one under <code>tenants:</code> in strayctl.yaml and restart.</Empty>}
      <div className="stack">
        {list?.map((tenant) => <TenantSection key={tenant.name} tenant={tenant} onChange={tenants.reload} />)}
      </div>
    </>
  );
}

function TenantSection({ tenant, onChange }: { tenant: TenantSummary; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const done = tenant.latest_completed_scan;
  const latest = tenant.latest_scan;
  const scanning = tenant.scanning || busy;
  const counts = done ? kindCounts(done.counts) : null;
  const total = done ? Object.values(done.counts).reduce((a, b) => a + (b ?? 0), 0) : 0;
  const href = `/tenants/${encodeURIComponent(tenant.name)}`;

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
    <section className="tenant" aria-label={tenant.name}>
      <div className="tenant-head">
        <div>
          <div className="sc-eyebrow">{tenant.environment} · {tenant.approval === "direct" ? "direct" : "pull request"}</div>
          <h2 className="sc-h2 mono"><Link to={href}>{tenant.name}</Link></h2>
        </div>
        <span className="spacer" />
        <button className="sc-btn sc-btn--secondary" onClick={scan} disabled={scanning}>
          <Icon name="scan" />{scanning ? "Scanning…" : "Scan now"}
        </button>
        <Link className="sc-btn sc-btn--primary" to={href}>Open drift explorer<Icon name="arrow-right" /></Link>
      </div>
      {error && <Callout kind="error" title="Couldn't start the scan.">{error}</Callout>}
      {latest?.status === "failed" && <Callout kind="error" title="Scan failed.">{latest.errors[0]}</Callout>}

      {!done && !scanning && <Empty title="Not scanned yet">Run a scan to compare this tenant with the repo.</Empty>}
      {done && counts && (
        <>
          <p className="sc-muted summary">
            <Icon name="clock" />
            <span>
              Last scan <When iso={done.finished_at} />.{" "}
              {counts.drifted + counts.unknown === 0
                ? "No drift found."
                : counts.drifted > 0
                  ? `${counts.drifted} item${counts.drifted === 1 ? " has" : "s have"} strayed.`
                  : ""}
              {done.repo_commit && <> Repo <code>{done.repo_commit.slice(0, 8)}</code>.</>}
              {done.repo_dirty && <span className="sc-fg--drifted"> Uncommitted changes in the repo.</span>}
            </span>
          </p>
          {done.errors.length > 0 && (
            <Callout kind="warn" title="Some items could not be read.">{done.errors.length} read error(s). Results may be incomplete.</Callout>
          )}
          <div className="tiles">
            {TILES.map(({ kind, meta }) => (
              <Tile key={kind} kind={kind} n={counts[kind]} meta={meta(counts[kind], total)} to={kind === "synced" ? undefined : link(tenant.name, kind)} />
            ))}
          </div>
        </>
      )}
      <Trend tenant={tenant.name} refresh={latest?.id} />
    </section>
  );
}

/** Drift per recent scan, oldest to newest. */
function Trend({ tenant, refresh }: { tenant: string; refresh: number | undefined }) {
  const history = useApi<Page<ScanSummary>>(`/api/tenants/${encodeURIComponent(tenant)}/scans${query({ limit: 20, r: refresh })}`);
  const scans = (history.data?.items ?? []).filter((s) => s.status === "completed").reverse();
  if (scans.length < 2) return null;
  const counts = scans.map((s) => kindCounts(s.counts).drifted);
  const max = Math.max(1, ...counts);
  return (
    <div className="sc-card trend-card">
      <h3 className="sc-h3 trend-title">Drifted items per scan</h3>
      <div className="trend" role="img" aria-label={`Drifted items in the last ${scans.length} scans: ${counts.join(", ")}`}>
        {counts.map((c, i) => (
          <span key={scans[i]?.id} className={c ? "bar bad" : "bar good"} style={{ height: `${Math.max(8, (c / max) * 100)}%` }} title={`${c} drifted`} />
        ))}
      </div>
    </div>
  );
}
