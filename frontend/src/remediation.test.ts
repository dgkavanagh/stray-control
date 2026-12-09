import { describe, expect, it } from "vitest";
import { canConfirm, panelView, resultSummary, shortHash } from "./remediation";
import type { RemediationPlan, RemediationResult } from "./types";

const plan = (over: Partial<RemediationPlan> = {}): RemediationPlan => ({
  offered: true,
  eligible: true,
  reason: null,
  command: "iructl profile push --force --id=x",
  environment: "dev",
  confirm_tenant: false,
  ...over,
});

describe("canConfirm", () => {
  it("allows an eligible dev plan without typing", () => {
    expect(canConfirm(plan(), "dev-tenant", "", false)).toBe(true);
  });
  it("never allows an ineligible plan, however much is typed", () => {
    expect(canConfirm(plan({ eligible: false, reason: "busy" }), "t", "t", false)).toBe(false);
  });
  it("needs the exact tenant name outside dev", () => {
    const prod = plan({ confirm_tenant: true, environment: "prod" });
    expect(canConfirm(prod, "prod-tenant", "", false)).toBe(false);
    expect(canConfirm(prod, "prod-tenant", "prod-tenan", false)).toBe(false);
    expect(canConfirm(prod, "prod-tenant", "Prod-Tenant", false)).toBe(false);
    expect(canConfirm(prod, "prod-tenant", " prod-tenant", false)).toBe(false);
    expect(canConfirm(prod, "prod-tenant", "prod-tenant", false)).toBe(true);
  });
  it("blocks a second click while a push is running", () => {
    expect(canConfirm(plan(), "t", "", true)).toBe(false);
  });
});

describe("shortHash", () => {
  it("shortens and tolerates null", () => {
    expect(shortHash("0123456789abcdef0123")).toBe("0123456789ab");
    expect(shortHash(null)).toBe("—");
  });
});

describe("panelView", () => {
  const result: RemediationResult = { id: 1, ok: true, exit_code: 0, output: "pushed", ran: true, rescan_id: 7 };
  it("shows the form for an eligible plan and the reason for an ineligible one", () => {
    expect(panelView(plan(), null)).toBe("form");
    expect(panelView(plan({ eligible: false, reason: "A scan is running; wait for it to finish." }), null)).toBe("blocked");
  });
  it("keeps showing the result after the re-scan makes the plan ineligible", () => {
    const rescanning = plan({ eligible: false, reason: "A scan is running; wait for it to finish." });
    expect(panelView(rescanning, result)).toBe("result");
    expect(panelView(plan(), result)).toBe("result");
  });
});

describe("resultSummary", () => {
  const base: RemediationResult = { id: 1, ok: true, exit_code: 0, output: "", ran: true, rescan_id: 2 };
  it("reports success", () => {
    expect(resultSummary(base).kind).toBe("ok");
  });
  it("says nothing was sent when iructl never ran", () => {
    const text = resultSummary({ ...base, ok: false, exit_code: null, ran: false, rescan_id: null });
    expect(text.kind).toBe("error");
    expect(text.title).toBe("Nothing was sent to the tenant.");
    expect(text.text).not.toMatch(/partly changed/);
  });
  it("warns that the tenant may have changed after a real failure", () => {
    const text = resultSummary({ ...base, ok: false, exit_code: 3 });
    expect(text.title).toContain("exit 3");
    expect(text.text).toMatch(/partly changed/);
  });
});
