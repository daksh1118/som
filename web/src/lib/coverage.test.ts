import type { CheckResponse, CheckResult } from "../api/client";
import { fixtures } from "../mocks/handlers";
import uiConfig from "../test/fixtures/ui-config.json";
import { alertViews, CATALOGUE_SIZE, coverage, headline } from "./coverage";

const performedAll = (res: CheckResponse): CheckResult[] =>
  res.checks.map((c) => ({ ...c, status: "performed" as const, reasons: [] }));

function clean(over: Partial<CheckResponse> = {}): CheckResponse {
  const base = fixtures.check;
  return { ...base, checks: performedAll(base), findings: [], alerts: [], may_state_no_problems: true, ...over };
}

describe("headline — what the UI may claim", () => {
  it("catalogue size matches the server's check list", () => {
    expect(uiConfig.checks).toHaveLength(CATALOGUE_SIZE);
  });

  it("states 'no problems' only when the server allows it, all checks performed and no findings", () => {
    expect(headline(clean())).toMatchObject({ tone: "ok", title: "No potential medication problems found" });
  });

  it("never states 'no problems' when the server flag is false", () => {
    const h = headline(clean({ may_state_no_problems: false }));
    expect(h.title).not.toMatch(/no potential medication problems/i);
  });

  it("never states 'no problems' when any check is partial, even if the flag is (wrongly) true", () => {
    const res = clean();
    const checks = res.checks.map((c, i) => (i === 4 ? { ...c, status: "partial" as const, reasons: ["eGFR unavailable"] } : c));
    const h = headline({ ...res, checks });
    expect(h.tone).toBe("warning");
    expect(h.title).toBe("Check incomplete");
    expect(h.lines[0]).toContain("1 of 14 checks were not fully performed");
    expect(h.lines[0]).toContain("not evidence of safety");
  });

  it("treats a missing catalogue check as incomplete", () => {
    const res = clean();
    const h = headline({ ...res, checks: res.checks.slice(0, 13) });
    expect(h.title).toBe("Check incomplete");
    expect(h.lines[0]).toContain("1 of 14");
  });

  it("never states 'no problems' when findings exist, even if the flag is (wrongly) true", () => {
    const f = fixtures.check.findings[0];
    if (!f) throw new Error("fixture");
    const h = headline(clean({ findings: [f] }));
    expect(h.title).not.toMatch(/no potential medication problems/i);
  });

  it("counts alerts for review and keeps the incomplete warning alongside them", () => {
    const h = headline(fixtures.check);
    expect(h.tone).toBe("danger");
    expect(h.title).toMatch(/^6 potential problems for review \(2 high priority\)$/);
    expect(h.lines[0]).toMatch(/Check incomplete: 13 of 14/);
    expect(h.lines).toContain("1 informational note below.");
  });

  it("reports alerts hidden by recent overrides without claiming safety", () => {
    const res = clean({ may_state_no_problems: false, findings: fixtures.check.findings });
    const alerts = fixtures.check.alerts.filter((a) => a.primary).map((a) => ({ ...a, tier: "suppressed" as const }));
    const h = headline({ ...res, alerts });
    expect(h.tone).toBe("neutral");
    expect(h.title).toBe("No alerts need review");
    expect(h.lines.join(" ")).toMatch(/7 alerts are hidden because you recently overrode them/);
  });
});

describe("alertViews / coverage", () => {
  it("orders by tier then final severity, and drops non-primary alerts", () => {
    const v = alertViews(fixtures.check);
    expect(v.map((x) => x.alert.tier)).toEqual(["interruptive", "interruptive", "passive", "passive", "passive", "passive", "info"]);
    expect(v[0]?.alert.final_severity).toBe("contraindicated");
    expect(v.every((x) => x.alert.primary)).toBe(true);
  });

  it("counts statuses", () => {
    const c = coverage(fixtures.degraded);
    expect(c.complete).toBe(false);
    expect(c.performed.length + c.partial.length + c.notPerformed.length).toBe(14);
    expect(c.notPerformed.length).toBeGreaterThan(0);
  });
});
