import { useState } from "react";
import { Link } from "react-router-dom";
import { ApiError, post } from "../api";
import { canConfirm, panelView, shortHash } from "../remediation";
import type { FindingDetail, RemediationResult } from "../types";
import { Callout, Field } from "./bits";
import { Icon } from "./Icon";

/**
 * Review and confirm a push to the tenant. Nothing is sent until the user confirms here; the request carries
 * the two hashes shown, so the server refuses if the repo or the tenant has changed since.
 * Server text (reasons, output) is shown only as React text nodes.
 */
export default function RemediationPanel({ f, onChanged }: { f: FindingDetail; onChanged: () => void }) {
  const plan = f.remediation;
  const [reviewing, setReviewing] = useState(false);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<RemediationResult | null>(null);

  const view = panelView(plan, result);
  if (view === "blocked") {
    return <Callout kind="warn" title="Cannot be pushed from here.">{plan.reason}</Callout>;
  }

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      setResult(
        await post<RemediationResult>(`/api/findings/${f.id}/remediate`, {
          repo_hash: f.repo_hash,
          live_hash: f.live_hash,
          confirm_tenant: plan.confirm_tenant ? typed : null,
        }),
      );
      setReviewing(false);
      onChanged();
    } catch (e) {
      setError(e instanceof ApiError || e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  if (view === "result" && result) {
    return (
      <section>
        <h2 className="sc-h3">Push result</h2>
        <Callout kind={result.ok ? "ok" : "error"} title={result.ok ? "iructl finished." : `iructl failed (exit ${result.exit_code ?? "none"}).`}>
          {result.ok
            ? "A new scan is checking whether the item now matches the repo."
            : "The tenant may be partly changed. Scan again before trying anything else."}
        </Callout>
        {result.output && <pre className="sc-card mono small remediation-output">{result.output}</pre>}
        <p>
          <Link to={`/tenants/${encodeURIComponent(f.tenant)}`} className="sc-link">Back to {f.tenant}</Link>
        </p>
      </section>
    );
  }

  return (
    <section>
      <h2 className="sc-h3">Push to the tenant</h2>
      {!reviewing ? (
        <button type="button" className="sc-btn sc-btn--secondary" onClick={() => setReviewing(true)}>
          <Icon name="warn" size={14} />Review push…
        </button>
      ) : (
        <div className="sc-card">
          <p>
            This overwrites the item in <b className="mono">{f.tenant}</b> ({plan.environment}) with the repo version
            {f.action === "create" ? ", creating it" : ""}. Changes made in the tenant since the repo version will be lost.
          </p>
          <dl className="fields">
            <Field label="Command"><span className="mono">{plan.command}</span></Field>
            <Field label="Repo commit"><span className="mono">{shortHash(f.repo_commit)}</span></Field>
            <Field label="Repo version"><span className="mono">{shortHash(f.repo_hash)}</span></Field>
            <Field label="Tenant version"><span className="mono">{shortHash(f.live_hash)}</span></Field>
          </dl>
          <p className="sc-muted small">
            If either version has changed since this scan, nothing is pushed and you are asked to scan again.
          </p>
          {plan.confirm_tenant && (
            <label className="confirm-name">
              <span className="sc-eyebrow">Type the tenant name to confirm</span>
              <input
                className="sc-input sc-input--mono"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                placeholder={f.tenant}
                autoComplete="off"
                spellCheck={false}
              />
            </label>
          )}
          {error && <Callout kind="error">{error}</Callout>}
          <div className="actions">
            <button type="button" className="sc-btn sc-btn--primary" disabled={!canConfirm(plan, f.tenant, typed, busy)} onClick={confirm}>
              {busy ? "Pushing…" : "Push now"}
            </button>
            <button type="button" className="sc-btn sc-btn--ghost" disabled={busy} onClick={() => { setReviewing(false); setTyped(""); setError(null); }}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
