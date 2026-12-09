import type { RemediationPlan, RemediationResult } from "./types";

/** The confirm button is enabled once the plan allows it and, outside dev, the tenant name has been typed exactly. */
export function canConfirm(plan: RemediationPlan, tenant: string, typed: string, busy: boolean): boolean {
  if (busy || !plan.eligible) return false;
  return !plan.confirm_tenant || typed === tenant;
}

/** First characters of a hash, enough to compare by eye. */
export function shortHash(hash: string | null): string {
  return hash ? hash.slice(0, 12) : "—";
}

/**
 * What the panel shows. A result always wins: a successful push starts a re-scan, the page reloads, and the plan
 * then says "a scan is running", which must not replace the outcome of the push the user just made.
 */
export function panelView(plan: RemediationPlan, result: RemediationResult | null): "result" | "blocked" | "form" {
  if (result) return "result";
  return plan.eligible ? "form" : "blocked";
}

/** The headline for a push result. A push that never started must not talk about a partly changed tenant. */
export function resultSummary(result: RemediationResult): { kind: "ok" | "error"; title: string; text: string } {
  if (result.ok) {
    return { kind: "ok", title: "iructl finished.", text: "A new scan is checking whether the item now matches the repo." };
  }
  if (!result.ran) {
    return {
      kind: "error",
      title: "Nothing was sent to the tenant.",
      text: "The write token could not be read. Fix iructl.token_ref in the config, restart the server and try again.",
    };
  }
  return {
    kind: "error",
    title: `iructl failed (exit ${result.exit_code ?? "none"}).`,
    text: "The tenant may be partly changed. A new scan is checking it; look at the result before trying again.",
  };
}
