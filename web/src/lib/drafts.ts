/**
 * Draft order form model ↔ API `DraftOrder`. Pure functions, unit-tested.
 * Values are passed through as entered; the server validates and normalises (S2/S4).
 * Nothing here computes a dose (out of scope: no automatic dose calculation).
 */
import type { CheckRequest, DraftOrder, Schemas } from "../api/client";

export type PeriodUnit = "h" | "d" | "wk";

export interface DraftRow {
  /** Stable client id (also the DraftOrder id → entry `draft:<id>`). */
  id: string;
  text: string;
  /** KB product/ingredient id or SNOMED code chosen by the clinician from candidates. */
  code: string | null;
  doseValue: string;
  doseUnit: string;
  frequency: string;
  period: string;
  periodUnit: PeriodUnit;
  route: string;
  asNeeded: boolean;
  /** Comma/space separated ICD-10 / SNOMED codes. */
  indications: string;
}

export const DOSE_UNITS = ["{tablet}", "{capsule}", "mg", "g", "ug", "mL", "[iU]"] as const;
export const DOSE_UNIT_LABEL: Record<string, string> = {
  "{tablet}": "tablet(s)",
  "{capsule}": "capsule(s)",
  mg: "mg",
  g: "g",
  ug: "microgram",
  mL: "mL",
  "[iU]": "IU",
};
export const ROUTES = ["oral", "intravenous", "intramuscular", "subcutaneous", "topical", "inhalation", "rectal", "sublingual",
  "transdermal", "ophthalmic", "otic", "nasal", "vaginal"] as const;

const NUMBER = /^\d+(\.\d+)?$/;
const INT = /^[1-9]\d{0,1}$/;
const CODE = /^[A-Za-z0-9.-]{1,64}$/;

export function emptyRow(id: string): DraftRow {
  return { id, text: "", code: null, doseValue: "", doseUnit: "{tablet}", frequency: "", period: "1", periodUnit: "d",
    route: "", asNeeded: false, indications: "" };
}

export interface RowProblems {
  dose?: string;
  frequency?: string;
  indications?: string;
}

/** Field-level problems the clinician must fix before the field is sent (never silently dropped). */
export function rowProblems(r: DraftRow): RowProblems {
  const p: RowProblems = {};
  if (r.doseValue.trim() && !NUMBER.test(r.doseValue.trim())) p.dose = "Enter the dose as a number, e.g. 1 or 0.5.";
  if (r.frequency.trim() && (!INT.test(r.frequency.trim()) || !NUMBER.test(r.period.trim()) || Number(r.period) <= 0)) {
    p.frequency = "Enter how many times per period, e.g. 3 times per 1 day.";
  }
  const bad = splitCodes(r.indications).filter((c) => !CODE.test(c));
  if (bad.length) p.indications = `Not a valid code: ${bad.join(", ")}`;
  return p;
}

export function splitCodes(s: string): string[] {
  return s.split(/[\s,;]+/).map((c) => c.trim()).filter(Boolean);
}

export function hasProblems(r: DraftRow): boolean {
  return Object.keys(rowProblems(r)).length > 0;
}

/** Row → DraftOrder; null when the row names no medicine yet. Rows with problems are not sent. */
export function toDraftOrder(r: DraftRow): DraftOrder | null {
  const text = r.text.trim();
  if (!text && !r.code) return null;
  if (hasProblems(r)) return null;
  const order: DraftOrder = { id: r.id, text: text || null, code: r.code, as_needed: r.asNeeded, indication_codes: [] };
  if (r.doseValue.trim()) order.dose = { value: r.doseValue.trim(), unit: r.doseUnit };
  if (r.frequency.trim()) order.timing = { frequency: Number(r.frequency), period: r.period.trim(), period_unit: r.periodUnit };
  if (r.route) order.route = r.route;
  const codes = splitCodes(r.indications);
  if (codes.length) order.indication_codes = codes.slice(0, 10);
  return order;
}

export function buildRequest(patientId: string, rows: readonly DraftRow[]): CheckRequest {
  return {
    patient_ref: `Patient/${patientId}`,
    draft_orders: rows.map(toDraftOrder).filter((o): o is DraftOrder => o !== null),
    options: { include_history: true },
  };
}

/** A confirmed extraction draft → form row (the clinician still sees and can edit every field). */
export function rowFromExtracted(id: string, d: Schemas["DraftCandidate"]): DraftRow {
  const o = d.order;
  const row = emptyRow(id);
  row.text = [o.drug_text, o.strength_value && `${o.strength_value}${o.strength_unit ? ` ${o.strength_unit}` : ""}`]
    .filter(Boolean)
    .join(" ");
  if (d.normalisation.status === "resolved" && d.normalisation.product_id) row.code = d.normalisation.product_id;
  // A dose is carried over only with a recognised unit: never pair a value with a guessed unit.
  if (o.dose_value && o.dose_unit && (DOSE_UNITS as readonly string[]).includes(o.dose_unit)) {
    row.doseValue = o.dose_value;
    row.doseUnit = o.dose_unit;
  }
  if (o.frequency) row.frequency = String(o.frequency);
  if (o.period) row.period = o.period;
  if (o.period_unit) row.periodUnit = o.period_unit;
  if (o.route && (ROUTES as readonly string[]).includes(o.route)) row.route = o.route;
  row.asNeeded = o.as_needed;
  return row;
}
