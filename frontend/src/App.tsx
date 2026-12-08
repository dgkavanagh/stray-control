import { Link, NavLink, Route, Routes } from "react-router-dom";
import { useApi } from "./api";
import Dashboard from "./pages/Dashboard";
import Explorer from "./pages/Explorer";
import FindingView from "./pages/FindingView";

interface Health {
  status: string;
  version: string;
  mode: string;
}

export default function App() {
  const health = useApi<Health>("/api/health");
  return (
    <>
      <header className="topbar">
        <Link to="/" className="brand">
          Stray-Control
        </Link>
        <nav>
          <NavLink to="/" end>
            Dashboard
          </NavLink>
        </nav>
        <span className="spacer" />
        {health.data && (
          <span className="muted small">
            {health.data.mode} mode · read-only · v{health.data.version}
          </span>
        )}
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/tenants/:tenant" element={<Explorer />} />
          <Route path="/findings/:id" element={<FindingView />} />
          <Route path="*" element={<p className="empty">Page not found. <Link to="/">Back to the dashboard</Link></p>} />
        </Routes>
      </main>
    </>
  );
}
