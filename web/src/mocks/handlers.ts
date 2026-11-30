/**
 * Mock API (MSW) over fixtures generated from the real backend (scripts/export_ui_fixtures.py).
 * Used by the tests and by the opt-in demo mode. SYNTHETIC — NOT FOR CLINICAL USE.
 *
 * Mock explanations only restate fields of the finding; they add no clinical content.
 */
import { delay, http, HttpResponse } from "msw";
import type { CheckRequest, CheckResponse, MedicationTimeline, ReleaseView, Schemas, UIConfig } from "../api/client";
import checkFixture from "../test/fixtures/check-response.json";
import degradedFixture from "../test/fixtures/check-degraded.json";
import timelineFixture from "../test/fixtures/timeline.json";
import uiConfigFixture from "../test/fixtures/ui-config.json";

export const fixtures = {
  check: checkFixture as unknown as CheckResponse,
  degraded: degradedFixture as unknown as CheckResponse,
  timeline: timelineFixture as unknown as MedicationTimeline,
  uiConfig: uiConfigFixture satisfies UIConfig,
};

export const ME_DOCTOR: Schemas["Me"] = { user_id: "u-doc", tenant_id: "t1", roles: ["doctor"], fhir_user: "Practitioner/doc-1", department: "medicine" };

export const RELEASES: ReleaseView[] = [
  {
    id: "2b7d3a52-0d8e-4c51-9a7c-1f0e9c3b8a10", version: "0.2.0-synthetic", status: "draft", checksum: "a".repeat(64), synthetic: true,
    source_name: "SOM synthetic fixture", source_version: "2", imported_by: "kb-admin", approved_by: null,
    loaded_at: "2026-11-27T10:00:00Z", activated_at: null, retired_at: null, gates_evaluated_at: null, gates: [],
  },
  {
    id: "8bde42e7-b59d-4f3e-8a1c-2d4e6f8a0b1c", version: "0.1.0-synthetic", status: "active", checksum: "b".repeat(64), synthetic: true,
    source_name: "SOM synthetic fixture", source_version: "1", imported_by: "kb-admin", approved_by: "kb-pharm",
    loaded_at: "2026-11-20T10:00:00Z", activated_at: "2026-11-20T12:00:00Z", retired_at: null,
    gates_evaluated_at: "2026-11-20T12:00:00Z", gates: [{ gate: "golden-suite", passed: true, detail: "304/304 golden cases passed" }],
  },
];

export const ANALYTICS_ROWS: Schemas["OverrideAnalyticsRow"][] = [
  { check_code: "C02", kind: "ddi", department: "medicine", shown: 40, interruptive: 12, override: 9, accept: 20, modify: 1, override_rate: 0.3 },
  { check_code: "C05", kind: "renal_avoid", department: "medicine", shown: 12, interruptive: 0, override: 1, accept: 3, modify: 0, override_rate: 0.25 },
  { check_code: "C14", kind: "polypharmacy", department: null, shown: 0, interruptive: 0, override: 0, accept: 0, modify: 0, override_rate: null },
];

/** Demo-grade normalisation: a draft naming "synprazol" without a chosen code needs selection. */
function normalisationFor(req: CheckRequest, base: CheckResponse): CheckResponse["normalisation"] {
  const choose = base.normalisation.find((n) => n.status === "needs_clinician_selection");
  return req.draft_orders.map((o) => {
    if (!o.code && choose && (o.text ?? "").toLowerCase().includes("synprazol")) return { ...choose, draft_id: o.id };
    if (!o.code && (o.text ?? "").toLowerCase().includes("unknownium")) {
      return { draft_id: o.id, status: "unresolved", method: "none", confidence: "0", product_id: null, ingredient_ids: [], candidates: [], notes: [] };
    }
    return { draft_id: o.id, status: "resolved", method: o.code ? "kb_product_id" : "brand_exact", confidence: "1", product_id: o.code ?? null, ingredient_ids: [], candidates: [], notes: [] };
  });
}

export function explanationEvents(res: CheckResponse): string {
  const events = res.alerts
    .filter((a) => a.primary && a.tier !== "suppressed")
    .map((a) => {
      const f = res.findings.find((x) => x.id === a.finding_id);
      if (!f) return "";
      const mgmt = f.details?.management;
      const exp = {
        finding_id: f.id, source: "template", language: "en", summary: f.summary,
        rationale: `Raised by rule ${f.rule_ref} (source: ${f.source_ref}).`, management: typeof mgmt === "string" ? mgmt : "",
        verifier_rejections: [],
      };
      return `event: explanation\ndata: ${JSON.stringify(exp)}\n\n`;
    });
  return events.join("") + `event: done\ndata: {"count": ${events.length}}\n\n`;
}

export const handlers = [
  http.get("/v1/me", () => HttpResponse.json(ME_DOCTOR)),
  http.get("/v1/config/ui", () => HttpResponse.json(fixtures.uiConfig)),
  http.post("/v1/checks", async ({ request }) => {
    const req = (await request.json()) as CheckRequest;
    await delay(150);
    return HttpResponse.json({ ...fixtures.check, normalisation: normalisationFor(req, fixtures.check) });
  }),
  http.get("/v1/checks/:id", () => HttpResponse.json(fixtures.check)),
  http.get("/v1/checks/:id/explanations", () =>
    new HttpResponse(explanationEvents(fixtures.check), { headers: { "Content-Type": "text/event-stream" } }),
  ),
  http.post("/v1/findings/:id/actions", async ({ params, request }) => {
    const body = (await request.json()) as { action: string };
    return HttpResponse.json({ action_id: "9a1b2c3d-0000-4000-8000-000000000001", finding_id: String(params.id), action: body.action });
  }),
  http.post("/v1/extract/medication-orders", () =>
    HttpResponse.json({
      source: "rule_based", requires_confirmation: true, warnings: [], rejected_orders: [],
      drafts: [{
        order: { drug_text: "Synthamol", strength_value: "500", strength_unit: "mg", dose_value: "1", dose_unit: "{tablet}", frequency: 3,
          period: "1", period_unit: "d", route: "oral", duration_days: 5, as_needed: false },
        normalisation: { status: "resolved", method: "brand_exact", confidence: "1", product_id: "prd.synthamol-500", candidates: [], components: [], notes: [] },
        rejected_fields: [],
      }],
    }),
  ),
  http.get("/v1/patients/:id/medication-timeline", () => HttpResponse.json(fixtures.timeline)),
  http.get("/v1/kb/releases", () => HttpResponse.json(RELEASES)),
  http.post("/v1/kb/releases", () =>
    HttpResponse.json({ release_id: "5c048cde-8c98-4b2b-a774-3f85b2c45009", status: "draft", checksum: "c".repeat(64) }, { status: 201 }),
  ),
  http.post("/v1/kb/releases/:id/activate", ({ params }) =>
    HttpResponse.json({ release_id: String(params.id), status: "active", gates: [{ gate: "golden-suite", passed: true, detail: "ok" }] }),
  ),
  http.post("/v1/kb/releases/:id/retire", ({ params }) =>
    HttpResponse.json({ ...RELEASES[0], id: String(params.id), status: "retired", retired_at: "2026-11-30T10:00:00Z" }),
  ),
  http.get("/v1/analytics/overrides", ({ request }) => {
    const u = new URL(request.url);
    return HttpResponse.json({ since: u.searchParams.get("since"), until: u.searchParams.get("until"), rows: ANALYTICS_ROWS });
  }),
];
