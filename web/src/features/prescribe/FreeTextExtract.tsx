/**
 * Free text / dictation → draft orders (S2). Extracted drafts are shown for confirmation;
 * only drafts the clinician explicitly selects are added, and every field stays editable.
 * The note text is data: it is sent for extraction only and never rendered as markup.
 */
import { useId, useState } from "react";
import { Button } from "react-aria-components";
import type { ExtractionResult, Schemas } from "../../api/client";
import { useExtract, useUiConfig } from "../../api/queries";
import { ErrorNotice } from "../../components/common";
import { DictateButton, dictationSupported } from "./DictateButton";

export function describeOrder(o: Schemas["ExtractedOrder"]): string {
  const parts = [
    o.drug_text,
    o.strength_value && `${o.strength_value}${o.strength_unit ? ` ${o.strength_unit}` : ""}`,
    o.dose_value && `dose ${o.dose_value}${o.dose_unit ? ` ${o.dose_unit}` : ""}`,
    o.frequency && `${o.frequency}× per ${o.period ?? "1"} ${o.period_unit ?? "d"}`,
    o.route,
    o.duration_days && `for ${o.duration_days} days`,
    o.as_needed && "as needed",
  ];
  return parts.filter(Boolean).join(" · ");
}

export function FreeTextExtract({ onConfirm }: { onConfirm: (drafts: Schemas["DraftCandidate"][]) => void }) {
  const [text, setText] = useState("");
  const [result, setResult] = useState<ExtractionResult | null>(null);
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [heard, setHeard] = useState(false);
  const extract = useExtract();
  const config = useUiConfig();
  const canDictate = config.data?.dictation === true && dictationSupported();
  const textId = useId();

  function run() {
    extract.mutate(text, {
      onSuccess: (r) => {
        setResult(r);
        setChosen(new Set());
        setHeard(false);
      },
    });
  }

  function toggle(i: number) {
    const next = new Set(chosen);
    if (next.has(i)) next.delete(i);
    else next.add(i);
    setChosen(next);
  }

  return (
    <div className="extract">
      <label htmlFor={textId}>Paste or dictate orders</label>
      <textarea id={textId} className="input" rows={3} maxLength={20000} value={text} onChange={(e) => setText(e.target.value)} />
      {canDictate && (
        <DictateButton
          onResult={(r) => {
            setText(r.transcript);
            setResult(r.extraction);
            setChosen(new Set());
            setHeard(true);
          }}
        />
      )}
      <Button className="btn" isDisabled={!text.trim() || extract.isPending} onPress={run}>
        {extract.isPending ? "Reading…" : "Read orders from text"}
      </Button>
      {extract.isError && <ErrorNotice error={extract.error} what="the extraction" />}
      {result && (
        <div className="extract-result" role="region" aria-label="Orders read from text">
          <p className="muted">
            {result.source === "llm" ? "Read by the language model and checked against your text." : "Read by the rule-based fallback reader."}{" "}
            Confirm each order before it is added; nothing is added automatically.
          </p>
          {heard && (
            <p className="notice notice-warning">
              Read from your recording. Check the text box: it shows what the speech program heard. If anything is wrong, correct
              the text and press "Read orders from text" again.
            </p>
          )}
          {result.warnings.length > 0 && (
            <ul className="notice notice-warning">
              {result.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          )}
          {result.drafts.length === 0 ? (
            <p>No orders could be read from this text. Enter them in the form instead.</p>
          ) : (
            <ul className="plain">
              {result.drafts.map((d, i) => (
                <li key={`${d.order.drug_text}-${i}`} className="extract-item">
                  <input
                    type="checkbox"
                    id={`${textId}-d${i}`}
                    checked={chosen.has(i)}
                    onChange={() => toggle(i)}
                  />
                  <label htmlFor={`${textId}-d${i}`}>{describeOrder(d.order)}</label>
                  {d.rejected_fields.length > 0 && (
                    <p className="muted">Not read (enter manually): {d.rejected_fields.join(", ")}</p>
                  )}
                  {d.normalisation.status !== "resolved" && <p className="muted">Medicine needs your selection after adding.</p>}
                </li>
              ))}
            </ul>
          )}
          {result.rejected_orders.length > 0 && (
            <p className="muted">{result.rejected_orders.length} fragment(s) could not be read as orders.</p>
          )}
          <Button
            className="btn btn-primary"
            isDisabled={chosen.size === 0}
            onPress={() => {
              onConfirm(result.drafts.filter((_, i) => chosen.has(i)));
              setResult(null);
              setText("");
              setHeard(false);
            }}
          >
            Add {chosen.size || ""} confirmed order{chosen.size === 1 ? "" : "s"}
          </Button>
        </div>
      )}
    </div>
  );
}
