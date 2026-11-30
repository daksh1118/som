/** Display helpers: human labels for coded values (no clinical content is generated here). */
import { v5 as uuidv5 } from "uuid";
import type { ActivityLabel, Severity, Tier } from "../api/client";

export const SEVERITY_LABEL: Record<Severity, string> = {
  contraindicated: "Contraindicated",
  major: "Major",
  moderate: "Moderate",
  minor: "Minor",
};

export const TIER_LABEL: Record<Tier, string> = {
  interruptive: "High priority",
  passive: "For review",
  info: "Information",
  suppressed: "Hidden (recent override)",
};

export const ACTIVITY_LABEL: Record<ActivityLabel, string> = {
  draft: "Being prescribed",
  confirmed_active: "Confirmed active",
  likely_active: "Likely active",
  historical: "Historical",
  unknown: "Status unknown",
};

export const EVIDENCE_LABEL: Record<string, string> = {
  prescribed: "prescribed",
  dispensed: "dispensed",
  reported: "patient-reported",
};

export const CHECK_STATUS_LABEL: Record<string, string> = {
  performed: "Performed",
  partial: "Partly performed",
  not_performed: "Not performed",
};

/** Row id of a persisted finding: uuid5(check run id, finding id), as the server stores it. */
export function findingRowId(checkId: string, findingId: string): string {
  return uuidv5(findingId, checkId);
}

const dateFmt = new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });
const dateTimeFmt = new Intl.DateTimeFormat("en-IN", {
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  timeZone: "UTC",
  timeZoneName: "short",
});

export function formatDate(iso: string | null | undefined): string {
  return iso ? dateFmt.format(new Date(iso)) : "—";
}

export function formatDateTime(iso: string | null | undefined): string {
  return iso ? dateTimeFmt.format(new Date(iso)) : "—";
}

export function humanise(key: string): string {
  const s = key.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** SHA-256 hex of a string (request fingerprint for idempotency keys). */
export async function sha256Hex(text: string): Promise<string> {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(d), (b) => b.toString(16).padStart(2, "0")).join("");
}
