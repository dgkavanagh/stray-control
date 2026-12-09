import { Link, useParams } from "react-router-dom";
import { useApi } from "../api";
import RemediationPanel from "../components/RemediationPanel";
import { Callout, Empty, ErrorNote, Field, Loading, StatusBadge, When, show } from "../components/bits";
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
  const { data: f, error, loading, reload } = useApi<FindingDetail>(`/api/findings/${id}`);
  if (loading && !f) return <Loading what="finding" />;
  if (!f) return <ErrorNote error={error ?? "Finding not found"} />;

  const info = f.diffs.filter((d) => d.kind === "info");
  const assignment = f.diffs.filter((d) => d.kind === "assignment");
  const content = f.diffs.filter((d) => d.kind === "content");

  return (
    <>
      <header className="page-head">
        <div>
          <div className="sc-eyebrow">
            <Link to="/">Tenants</Link> / <Link to={`/tenants/${encodeURIComponent(f.tenant)}?scan=${f.scan_id}`} className="mono">{f.tenant}</Link>
          </div>
          <h1 className="sc-h1 title">{f.name} <StatusBadge status={f.status} /></h1>
        </div>
      </header>
      <div className="sc-card">
        <dl className="fields">
          <Field label="Type">{TYPE_LABEL[f.resource_type]}</Field>
          <Field label="Item ID"><span className="mono">{f.item_id}</span></Field>
          <Field label="Repo path"><span className="mono">{f.repo_path ?? "— (not in repo)"}</span></Field>
          <Field label="Changed in tenant"><When iso={f.live_updated_at} /></Field>
          <Field label="Would be fixed by">{ACTION_TEXT[f.action] ?? f.action}</Field>
        </dl>
      </div>
      {f.note && <Callout kind="note">{f.note}</Callout>}

      {f.diffs.length === 0 && f.status !== "in_sync" && <Empty title="No field-level differences recorded">This finding has no line or field changes to show.</Empty>}

      {info.length > 0 && (
        <section>
          <h2 className="sc-h3">Settings</h2>
          <div className="sc-card sc-card--flush">
            <div className="sc-tablewrap">
              <table className="sc-table">
                <thead><tr><th>Field</th><th>Expected · repo</th><th>Actual · tenant</th></tr></thead>
                <tbody>
                  {info.map((d) => (
                    <tr key={d.path}>
                      <td className="id">{d.path}</td>
                      <td className="id">{show(d.repo)}</td>
                      <td className="id">{show(d.live)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      )}

      {assignment.length > 0 && (
        <section>
          <h2 className="sc-h3">Blueprint assignments</h2>
          <div className="sc-card sc-card--flush">
            <div className="sc-tablewrap">
              <table className="sc-table">
                <thead><tr><th>Blueprint</th><th>Expected · repo</th><th>Actual · tenant</th></tr></thead>
                <tbody>
                  {assignment.map((d) => (
                    <tr key={d.path}><td>{d.path}</td><td className="id">{show(d.repo)}</td><td className="id">{show(d.live)}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      )}

      {content.map((d) => <ContentDiff key={d.path} diff={d} tenant={f.tenant} />)}

      {f.remediation.offered ? (
        <RemediationPanel f={f} onChanged={reload} />
      ) : (
        <Callout kind="note" title="Nothing to push.">This finding has no automatic action. Fix the item in your MDM or in the repo, then scan again.</Callout>
      )}
    </>
  );
}

function ContentDiff({ diff, tenant }: { diff: FieldDiff; tenant: string }) {
  return (
    <section>
      <h2 className="sc-h3">Content: <span className="mono">{diff.path}</span></h2>
      {diff.changes.length > 0 && (
        <ul className="changes">{diff.changes.map((c) => <li key={c} className="mono small">{c}</li>)}</ul>
      )}
      {diff.text_diff ? <DiffView diff={diff.text_diff} actual={`Actual · ${tenant}`} /> : <p className="sc-muted">No line diff available.</p>}
    </section>
  );
}
