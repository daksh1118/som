/**
 * Shared presentational components. Severity and status are never conveyed by colour alone
 * (WCAG 1.4.1): each badge carries a text label and a distinct shape glyph.
 */
import type { ReactNode } from "react";
import { ApiError, type ActivityLabel, type CheckResponse, type Severity, type Tier } from "../api/client";
import type { Headline } from "../lib/coverage";
import { ACTIVITY_LABEL, EVIDENCE_LABEL, SEVERITY_LABEL, TIER_LABEL } from "../lib/format";

const SEVERITY_GLYPH: Record<Severity, string> = { contraindicated: "⛔", major: "▲", moderate: "◆", minor: "●" };

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <span className={`badge sev-${severity}`}>
      <span aria-hidden="true">{SEVERITY_GLYPH[severity]} </span>
      {SEVERITY_LABEL[severity]}
    </span>
  );
}

export function TierBadge({ tier }: { tier: Tier }) {
  return <span className={`badge tier-${tier}`}>{TIER_LABEL[tier]}</span>;
}

export function ActivityBadge({ activity, evidence }: { activity: ActivityLabel; evidence?: readonly string[] | undefined }) {
  const ev = (evidence ?? []).map((e) => EVIDENCE_LABEL[e] ?? e);
  return (
    <span className={`badge act-${activity}`}>
      {ACTIVITY_LABEL[activity]}
      {ev.length > 0 && <span className="badge-sub"> ({ev.join(", ")})</span>}
    </span>
  );
}

export function SyntheticNotice() {
  return (
    <div className="notice notice-synthetic" role="note">
      <strong>SYNTHETIC KNOWLEDGE BASE — NOT FOR CLINICAL USE.</strong> Alerts come from test data, not clinical knowledge.
    </div>
  );
}

/** Response banners (degradation, incompleteness). The synthetic banner is rendered separately. */
export function Banners({ banners }: { banners: readonly string[] }) {
  const shown = banners.filter((b) => !b.startsWith("SYNTHETIC"));
  if (shown.length === 0) return null;
  return (
    <ul className="notice notice-warning banner-list" aria-label="Check notices">
      {shown.map((b) => (
        <li key={b}>{b}</li>
      ))}
    </ul>
  );
}

/** Error display. An unavailable service is stated plainly, with the fail-safe instruction. */
export function ErrorNotice({ error, what }: { error: unknown; what: string }) {
  const e = error instanceof ApiError ? error : null;
  if (e?.unavailable && what === "check") {
    return (
      <div className="notice notice-danger" role="alert">
        <strong>Medication safety check unavailable.</strong> No check was performed for the current orders.{" "}
        {e.detail && <span>{e.detail} </span>}
        Prescribing is not blocked — review the medication list manually.
      </div>
    );
  }
  return (
    <div className="notice notice-danger" role="alert">
      <strong>{e ? e.title : `Could not load ${what}`}.</strong> {e?.detail}
      {e && e.problems.length > 0 && (
        <ul>
          {e.problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function HeadlineBox({ headline }: { headline: Headline }) {
  return (
    <div className={`headline tone-${headline.tone}`} data-testid="headline">
      <p className="headline-title">{headline.title}</p>
      {headline.lines.map((l) => (
        <p key={l}>{l}</p>
      ))}
    </div>
  );
}

export function Stamp({ res }: { res: CheckResponse }) {
  return (
    <p className="stamp">
      Engine {res.engine_version} · policy {res.policy_version} · KB {res.kb.version}
      {res.kb.synthetic ? " (synthetic)" : ""} · check <code>{res.id}</code>
      {!res.persisted && <strong> · not recorded</strong>}
    </p>
  );
}

export function Section({ title, children, id }: { title: string; children: ReactNode; id?: string }) {
  return (
    <section aria-labelledby={id} className="section">
      <h2 id={id}>{title}</h2>
      {children}
    </section>
  );
}

export function Loading({ label }: { label: string }) {
  return (
    <p role="status" className="loading">
      {label}…
    </p>
  );
}
