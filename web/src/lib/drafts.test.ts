import type { Schemas } from "../api/client";
import { buildRequest, emptyRow, rowFromExtracted, rowProblems, splitCodes, toDraftOrder } from "./drafts";
import { findingRowId } from "./format";

describe("draft rows", () => {
  it("skips rows that name no medicine", () => {
    expect(toDraftOrder(emptyRow("o0"))).toBeNull();
    expect(buildRequest("p1", [emptyRow("o0")])).toEqual({ patient_ref: "Patient/p1", draft_orders: [], options: { include_history: true } });
  });

  it("maps all entered fields", () => {
    const r = { ...emptyRow("o1"), text: " Synfarin 5 ", doseValue: "0.5", frequency: "2", period: "1", periodUnit: "d" as const,
      route: "oral", asNeeded: true, indications: "I48, Z79.01" };
    expect(toDraftOrder(r)).toEqual({
      id: "o1", text: "Synfarin 5", code: null, as_needed: true, dose: { value: "0.5", unit: "{tablet}" },
      timing: { frequency: 2, period: "1", period_unit: "d" }, route: "oral", indication_codes: ["I48", "Z79.01"],
    });
  });

  it("keeps a clinician-chosen code", () => {
    expect(toDraftOrder({ ...emptyRow("o1"), text: "synprazol", code: "prd.synprazole-20" })?.code).toBe("prd.synprazole-20");
  });

  it("flags invalid fields and does not send that row", () => {
    const r = { ...emptyRow("o1"), text: "x", doseValue: "1/2", frequency: "0", indications: "I48 <script>" };
    const p = rowProblems(r);
    expect(p.dose).toBeDefined();
    expect(p.frequency).toBeDefined();
    expect(p.indications).toContain("<script>");
    expect(toDraftOrder(r)).toBeNull();
  });

  it("splits codes on commas, semicolons and spaces", () => {
    expect(splitCodes(" A, B;C  D ")).toEqual(["A", "B", "C", "D"]);
  });
});

describe("rowFromExtracted", () => {
  const base: Schemas["DraftCandidate"] = {
    order: { drug_text: "Synthamol", strength_value: "500", strength_unit: "mg", dose_value: "1", dose_unit: "{tablet}",
      frequency: 3, period: "1", period_unit: "d", route: "oral", duration_days: 5, as_needed: false },
    normalisation: { status: "resolved", method: "brand_exact", confidence: "1", product_id: "prd.synthamol-500", candidates: [], components: [], notes: [] },
    rejected_fields: [],
  };

  it("carries over the extracted fields and the resolved product", () => {
    const r = rowFromExtracted("o5", base);
    expect(r).toMatchObject({ text: "Synthamol 500 mg", code: "prd.synthamol-500", doseValue: "1", doseUnit: "{tablet}", frequency: "3", route: "oral" });
  });

  it("never pairs a dose with a guessed unit", () => {
    const r = rowFromExtracted("o5", { ...base, order: { ...base.order, dose_unit: "puffs" } });
    expect(r.doseValue).toBe("");
    const r2 = rowFromExtracted("o5", { ...base, order: { ...base.order, dose_unit: null } });
    expect(r2.doseValue).toBe("");
  });

  it("leaves unresolved medicines for clinician selection", () => {
    const r = rowFromExtracted("o5", { ...base, normalisation: { ...base.normalisation, status: "needs_clinician_selection", product_id: null } });
    expect(r.code).toBeNull();
  });
});

it("finding row id matches the server's uuid5(check id, finding id)", () => {
  // Value computed by Python: uuid.uuid5(uuid.UUID("6f1c2a4e-1d2b-4c3a-9e8f-0a1b2c3d4e5f"), "abc")
  expect(findingRowId("6f1c2a4e-1d2b-4c3a-9e8f-0a1b2c3d4e5f", "abc")).toBe(PY_UUID5);
});

const PY_UUID5 = "56d01455-8744-5645-b9ea-915e5f66b584";
