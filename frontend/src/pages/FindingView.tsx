import { Link, useParams } from "react-router-dom";
import { useApi } from "../api";
import { ErrorNote, Field, Loading, StatusBadge, When, show } from "../components/bits";
import DiffView from "../components/DiffView";
import { TYPE_LABEL, type FieldDiff, type FindingDetail } from "../types";

const ACTION_TEXT: Record<string, string> = {
  push: "Push the repo version to the tenant (iructl push --force)",
  create: "Create the item in the tenant from the repo (iructl push)",
  assign: "Assign the item to the declared Blueprint (iructl --preview push)",
  import: "Import the live item into the repo (iructl pull) — never deleted automatically",
  none: "No automatic action",
};

export default function FindingView() {
  const { id } = useParams();
  const { data: f, error, loading } = useApi<FindingDetail>(`/api/findings/${id}`);
  if (loading && !f) return <Loading what="finding" />;
  if (!f) return <ErrorNote error={error ?? "Finding not found"} />;

  const info = f.diffs.filter((d) => d.kind === "info");
  const assignment = f.diffs.filter((d) => d.kind === "assignment");
  const content = f.diffs.filter((d) => d.kind === "content");

  return (
    <>
      <p className="crumbs">
        <Link to="/">Tenants</Link> / <Link to={`/tenants/${encodeURIComponent(f.tenant)}?scan=${f.scan_id}`}>{f.tenant}</Link> / {f.name}
      </p>
      <div className="row">
        <h1>{f.name}</h1>
        <StatusBadge status={f.status} />
      </div>
      <dl className="fields">
        <Field label="Type">{TYPE_LABEL[f.resource_type]}</Field>
        <Field label="Item ID"><code>{f.item_id}</code></Field>
        <Field label="Repo path"><code>{f.repo_path ?? "— (not in repo)"}</code></Field>
        <Field label="Changed in tenant"><When iso={f.live_updated_at} /></Field>
        <Field label="Would be fixed by">{ACTION_TEXT[f.action] ?? f.action}</Field>
      </dl>
      {f.note && <p className="note">{f.note}</p>}
      <p className="muted small">Read-only: remediation is not available yet.</p>

      {f.diffs.length === 0 && f.status !== "in_sync" && <p className="empty">No field-level differences were recorded for this finding.</p>}

      {info.length > 0 && (
        <section>
          <h2>Settings</h2>
          <table className="table">
            <thead><tr><th>Field</th><th>Repo (desired)</th><th>Live tenant (actual)</th></tr></thead>
            <tbody>
              {info.map((d) => (
                <tr key={d.path}>
                  <td className="mono">{d.path}</td>
                  <td className="removed-text mono">{show(d.repo)}</td>
                  <td className="added-text mono">{show(d.live)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {assignment.length > 0 && (
        <section>
          <h2>Blueprint assignments</h2>
          <table className="table">
            <thead><tr><th>Blueprint</th><th>Repo (desired)</th><th>Live tenant (actual)</th></tr></thead>
            <tbody>
              {assignment.map((d) => (
                <tr key={d.path}><td>{d.path}</td><td>{show(d.repo)}</td><td>{show(d.live)}</td></tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {content.map((d) => <ContentDiff key={d.path} diff={d} />)}
    </>
  );
}

function ContentDiff({ diff }: { diff: FieldDiff }) {
  return (
    <section>
      <h2>Content: <span className="mono">{diff.path}</span></h2>
      {diff.changes.length > 0 && (
        <ul className="changes">{diff.changes.map((c) => <li key={c} className="mono small">{c}</li>)}</ul>
      )}
      {diff.text_diff ? <DiffView diff={diff.text_diff} /> : <p className="muted">No line diff available.</p>}
    </section>
  );
}
