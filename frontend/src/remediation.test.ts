import { describe, expect, it } from "vitest";
import { canConfirm, shortHash } from "./remediation";
import type { RemediationPlan } from "./types";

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
