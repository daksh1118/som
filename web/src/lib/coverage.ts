/**
 * What the UI may say about a check result. This is safety-critical presentation logic:
 *
 * - "No potential problems found" is shown ONLY when the server says it may be stated
 *   (`may_state_no_problems`) AND every catalogue check was PERFORMED AND there are no
 *   findings. Three independent conditions, so one wrong flag cannot produce the claim.
 * - Whenever any check is PARTIAL or NOT_PERFORMED, the headline says the check is
 *   incomplete and that the absence of an alert is not evidence of safety.
 */
import type { Alert, CheckResponse, CheckResult, Finding, Severity, Tier } from "../api/client";

/** Size of the check catalogue (C01–C14). Must match `/v1/config/ui` (tested). */
export const CATALOGUE_SIZE = 14;

export const SEVERITY_RANK: Record<Severity, number> = { contraindicated: 0, major: 1, moderate: 2, minor: 3 };
const TIER_RANK: Record<Tier, number> = { interruptive: 0, passive: 1, info: 2, suppressed: 3 };

export interface AlertView {
  alert: Alert;
  finding: Finding;
  related: Finding[];
}

/** Primary alerts joined to their findings, ordered by tier, final severity, then summary. */
export function alertViews(res: CheckResponse): AlertView[] {
  const byId = new Map(res.findings.map((f) => [f.id, f]));
  const out: AlertView[] = [];
  for (const alert of res.alerts) {
    const finding = byId.get(alert.finding_id);
    if (!finding || !alert.primary) continue;
    const related = alert.related_finding_ids.map((id) => byId.get(id)).filter((f): f is Finding => f !== undefined);
    out.push({ alert, finding, related });
  }
  return out.sort(
    (a, b) =>
      TIER_RANK[a.alert.tier] - TIER_RANK[b.alert.tier] ||
      SEVERITY_RANK[a.alert.final_severity] - SEVERITY_RANK[b.alert.final_severity] ||
      a.finding.summary.localeCompare(b.finding.summary),
  );
}

export interface Coverage {
  performed: CheckResult[];
  partial: CheckResult[];
  notPerformed: CheckResult[];
  /** Every catalogue check present and PERFORMED. */
  complete: boolean;
}

export function coverage(res: CheckResponse): Coverage {
  const performed = res.checks.filter((c) => c.status === "performed");
  const partial = res.checks.filter((c) => c.status === "partial");
  const notPerformed = res.checks.filter((c) => c.status === "not_performed");
  const codes = new Set(res.checks.map((c) => c.code));
  return {
    performed,
    partial,
    notPerformed,
    complete: codes.size === CATALOGUE_SIZE && performed.length === res.checks.length,
  };
}

export type Tone = "ok" | "neutral" | "warning" | "danger";

export interface Headline {
  tone: Tone;
  title: string;
  lines: string[];
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

export function headline(res: CheckResponse): Headline {
  const views = alertViews(res);
  const interruptive = views.filter((v) => v.alert.tier === "interruptive").length;
  const attention = views.filter((v) => v.alert.tier === "interruptive" || v.alert.tier === "passive").length;
  const info = views.filter((v) => v.alert.tier === "info").length;
  const suppressed = views.filter((v) => v.alert.tier === "suppressed").length;
  const cov = coverage(res);
  const incompleteCount = cov.partial.length + cov.notPerformed.length + (CATALOGUE_SIZE - new Set(res.checks.map((c) => c.code)).size);
  const incompleteLine = `Check incomplete: ${incompleteCount} of ${CATALOGUE_SIZE} checks were not fully performed. The absence of an alert is not evidence of safety.`;
  const extra: string[] = [];
  if (info) extra.push(`${plural(info, "informational note", "informational notes")} below.`);
  if (suppressed) {
    extra.push(`${plural(suppressed, "alert is", "alerts are")} hidden because you recently overrode ${suppressed === 1 ? "it" : "them"} for this patient.`);
  }

  if (attention > 0) {
    return {
      tone: interruptive > 0 ? "danger" : "warning",
      title: `${plural(attention, "potential problem", "potential problems")} for review` + (interruptive ? ` (${interruptive} high priority)` : ""),
      lines: [...(cov.complete ? [] : [incompleteLine]), ...extra],
    };
  }
  if (res.may_state_no_problems && cov.complete && res.findings.length === 0) {
    return {
      tone: "ok",
      title: "No potential medication problems found",
      lines: [`All ${CATALOGUE_SIZE} checks were fully performed.`],
    };
  }
  if (!cov.complete) {
    return { tone: "warning", title: "Check incomplete", lines: [incompleteLine, ...extra] };
  }
  return { tone: "neutral", title: "No alerts need review", lines: extra };
}
