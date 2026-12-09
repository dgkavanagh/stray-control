import type { RemediationPlan } from "./types";

/** The confirm button is enabled once the plan allows it and, outside dev, the tenant name has been typed exactly. */
export function canConfirm(plan: RemediationPlan, tenant: string, typed: string, busy: boolean): boolean {
  if (busy || !plan.eligible) return false;
  return !plan.confirm_tenant || typed === tenant;
}

/** First characters of a hash, enough to compare by eye. */
export function shortHash(hash: string | null): string {
  return hash ? hash.slice(0, 12) : "—";
}
