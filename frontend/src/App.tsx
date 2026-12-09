import { Link, NavLink, Route, Routes } from "react-router-dom";
import { useApi } from "./api";
import { Icon, Wordmark } from "./components/Icon";
import Dashboard from "./pages/Dashboard";
import Explorer from "./pages/Explorer";
import FindingView from "./pages/FindingView";
import { DRIFT_STATUSES, type TenantSummary } from "./types";

interface Health {
  status: string;
  version: string;
  mode: string;
}

export default function App() {
  const health = useApi<Health>("/api/health");
  const tenants = useApi<TenantSummary[]>("/api/tenants", 30_000);
  return (
    <div className="sc app">
      <header className="sc-appbar">
        <Link to="/" aria-label="Stray Control home" className="brand">
          <Wordmark />
        </Link>
        <span className="spacer" />
        {tenants.data?.some((t) => t.remediation_enabled) ? (
          <span className="sc-ro" title="At least one tenant allows pushing from the repo"><Icon name="warn" size={12} />Writes enabled</span>
        ) : (
          <span className="sc-ro"><Icon name="lock" size={12} />Read-only</span>
        )}
      </header>
      <div className="shell">
        <nav className="sc-sidenav" aria-label="Primary">
          <NavLink to="/" end className="sc-navitem">
            <Icon name="dashboard" />
            <span>Dashboard</span>
          </NavLink>
          {(tenants.data?.length ?? 0) > 0 && <div className="sc-navsec">Tenants</div>}
          {tenants.data?.map((t) => {
            const drift = DRIFT_STATUSES.reduce((n, s) => n + (t.latest_completed_scan?.counts[s] ?? 0), 0);
            return (
              <NavLink key={t.name} to={`/tenants/${encodeURIComponent(t.name)}`} className="sc-navitem">
                <Icon name="explorer" />
                <span className="mono nav-name">{t.name}</span>
                {t.latest_completed_scan && drift > 0 && <span className="sc-count">{drift}</span>}
              </NavLink>
            );
          })}
          <div className="spacer" />
          {health.data && (
            <div className="navfoot">
              strayctl {health.data.version}<br />
              {health.data.mode} mode<br />
              MIT licence
            </div>
          )}
        </nav>
        <main>
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/tenants/:tenant" element={<Explorer />} />
            <Route path="/findings/:id" element={<FindingView />} />
            <Route path="*" element={<p className="sc-muted">Nothing here. <Link to="/" className="sc-link">Back to the dashboard</Link>.</p>} />
          </Routes>
        </main>
      </div>
    </div>
  );
}
