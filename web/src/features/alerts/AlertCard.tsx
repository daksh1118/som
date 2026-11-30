/**
 * One alert: summary (< 140 chars), severity, tier, medicines with evidence labels, rule id,
 * KB release, source citation, the KB management note, and the clinician actions (S10).
 * The system never changes an order: "Modify order" records the intent and focuses the order.
 */
import { useState } from "react";
import { Button } from "react-aria-components";
import type { CheckResponse, Schemas } from "../../api/client";
import { newIdempotencyKey, useFindingAction, type ActionKind } from "../../api/queries";
import { ActivityBadge, ErrorNotice, SeverityBadge, TierBadge } from "../../components/common";
import type { AlertView } from "../../lib/coverage";
import { OverrideDialog } from "../override/OverrideDialog";

export interface AlertCardProps {
  view: AlertView;
  res: CheckResponse;
  reasons: readonly Schemas["OverrideReason"][];
  /** Omitted on the detail page itself. */
  onOpenDetail?: ((findingId: string) => void) | undefined;
  onModify?: ((entryIds: string[]) => void) | undefined;
}

const DONE_TEXT: Record<ActionKind, string> = {
  accept: "Accepted",
  override: "Overridden",
  modify: "Marked for order change",
};

export function noteOf(details: Record<string, unknown>): string | undefined {
  const v = details.management ?? details.note;
  return typeof v === "string" && v ? v : undefined;
}

export function AlertCard({ view, res, reasons, onOpenDetail, onModify }: AlertCardProps) {
  const { alert, finding, related } = view;
  const [overriding, setOverriding] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [keys] = useState(() => ({ accept: newIdempotencyKey(), modify: newIdempotencyKey() }));
  const act = useFindingAction();
  const evidence = new Map(res.medications.map((m) => [m.entry_id, m.evidence]));
  const note = noteOf(finding.details ?? {});
  const headingId = `alert-${finding.id}`;
  const draftIds = finding.medicines.filter((m) => m.activity === "draft").map((m) => m.entry_id);

  function record(action: "accept" | "modify") {
    act.mutate(
      { checkId: res.id, findingId: finding.id, action, idempotencyKey: keys[action] },
      {
        onSuccess: () => {
          setDone(DONE_TEXT[action]);
          if (action === "modify") onModify?.(draftIds);
        },
      },
    );
  }

  return (
    <article className={`alert-card tier-${alert.tier} sev-${alert.final_severity}`} aria-labelledby={headingId}>
      <header className="alert-head">
        <h3 id={headingId}>{finding.summary}</h3>
        <div className="badges">
          <SeverityBadge severity={alert.final_severity} />
          <TierBadge tier={alert.tier} />
        </div>
      </header>
      {alert.modifiers.length > 0 && (
        <p className="muted">
          Raised from {alert.base_severity} by: {alert.modifiers.join(", ")}
        </p>
      )}
      <ul className="med-list" aria-label="Medicines involved">
        {finding.medicines.map((m) => (
          <li key={m.entry_id}>
            <span className="med-name">{m.display}</span> <ActivityBadge activity={m.activity} evidence={evidence.get(m.entry_id)} />
          </li>
        ))}
      </ul>
      {note && (
        <p>
          <span className="label">Knowledge-base note:</span> {note}
        </p>
      )}
      {related.length > 0 && (
        <p className="muted">
          Related: {related.map((r) => r.summary).join("; ")}
        </p>
      )}
      <p className="meta">
        {finding.check_code} · rule <code>{finding.rule_ref}</code> · source {finding.source_ref} · KB {res.kb.version}
      </p>
      {done ? (
        <p role="status" className="action-done">
          {done}.
        </p>
      ) : (
        <div className="actions">
          {onOpenDetail && (
            <Button className="btn" onPress={() => onOpenDetail(finding.id)}>
              Details and explanation
            </Button>
          )}
          {alert.tier !== "info" && (
            <>
              <Button className="btn" isDisabled={!res.persisted || act.isPending} onPress={() => record("accept")}>
                Accept
              </Button>
              <Button className="btn" isDisabled={!res.persisted || act.isPending} onPress={() => setOverriding(true)}>
                Override…
              </Button>
              {draftIds.length > 0 && (
                <Button className="btn" isDisabled={!res.persisted || act.isPending} onPress={() => record("modify")}>
                  Modify order
                </Button>
              )}
            </>
          )}
        </div>
      )}
      {!res.persisted && alert.tier !== "info" && (
        <p className="muted">This result was not recorded, so actions cannot be saved.</p>
      )}
      {act.isError && <ErrorNotice error={act.error} what="the action" />}
      {overriding && (
        <OverrideDialog
          checkId={res.id}
          finding={finding}
          reasons={reasons}
          onClose={() => setOverriding(false)}
          onRecorded={(code) => {
            setOverriding(false);
            setDone(`${DONE_TEXT.override}: ${reasons.find((r) => r.code === code)?.display ?? code}`);
          }}
        />
      )}
    </article>
  );
}
