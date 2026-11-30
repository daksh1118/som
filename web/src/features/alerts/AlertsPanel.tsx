/**
 * Result panel: headline (what may be said), banners, alerts by tier, and the check list.
 * High-priority alerts come first; information is visually quieter; alerts hidden because
 * of a recent override are collapsed but available.
 */
import type { CheckResponse, Schemas, Tier } from "../../api/client";
import { CheckCoverage } from "../../components/CheckCoverage";
import { Banners, HeadlineBox, Stamp } from "../../components/common";
import { alertViews, headline } from "../../lib/coverage";
import { AlertCard } from "./AlertCard";

export interface AlertsPanelProps {
  res: CheckResponse;
  reasons: readonly Schemas["OverrideReason"][];
  onOpenDetail: (findingId: string) => void;
  onModify?: ((entryIds: string[]) => void) | undefined;
}

const SECTIONS: { tier: Tier; title: string }[] = [
  { tier: "interruptive", title: "High priority" },
  { tier: "passive", title: "For review" },
  { tier: "info", title: "Information" },
];

export function AlertsPanel({ res, reasons, onOpenDetail, onModify }: AlertsPanelProps) {
  const views = alertViews(res);
  const hl = headline(res);
  const hidden = views.filter((v) => v.alert.tier === "suppressed");
  const card = (v: (typeof views)[number]) => (
    <li key={v.finding.id}>
      <AlertCard view={v} res={res} reasons={reasons} onOpenDetail={onOpenDetail} onModify={onModify} />
    </li>
  );
  return (
    <div className="alerts-panel">
      <HeadlineBox headline={hl} />
      <Banners banners={res.banners} />
      {SECTIONS.map(({ tier, title }) => {
        const items = views.filter((v) => v.alert.tier === tier);
        if (items.length === 0) return null;
        return (
          <section key={tier} aria-labelledby={`sec-${tier}`} className={`tier-section tier-section-${tier}`}>
            <h3 id={`sec-${tier}`} className="tier-title">
              {title} ({items.length})
            </h3>
            <ul className="plain card-list">{items.map(card)}</ul>
          </section>
        );
      })}
      {hidden.length > 0 && (
        <details className="tier-section">
          <summary>Hidden after your recent override ({hidden.length})</summary>
          <ul className="plain card-list">{hidden.map(card)}</ul>
        </details>
      )}
      <CheckCoverage res={res} />
      <Stamp res={res} />
    </div>
  );
}
