/** Structured draft-order rows with per-row KB mapping status and candidate selection (S4). */
import { forwardRef } from "react";
import { Button } from "react-aria-components";
import type { Schemas } from "../../api/client";
import { DOSE_UNIT_LABEL, DOSE_UNITS, ROUTES, rowProblems, type DraftRow, type PeriodUnit } from "../../lib/drafts";

type Normalisation = Schemas["DraftNormalisation"];

export interface DraftRowEditorProps {
  index: number;
  row: DraftRow;
  normalisation: Normalisation | undefined;
  onChange: (row: DraftRow) => void;
  onRemove: () => void;
}

function MappingStatus({ row, n, onChange }: { row: DraftRow; n: Normalisation | undefined; onChange: (r: DraftRow) => void }) {
  if (!n || (!row.text.trim() && !row.code)) return null;
  if (n.status === "resolved") {
    return (
      <p className="mapping mapping-ok" id={`map-${row.id}`}>
        <span aria-hidden="true">✓ </span>Recognised{n.method === "kb_product_id" ? " (your selection)" : ""}
        {n.ingredient_ids.length > 0 && <>: {n.ingredient_ids.map((i) => i.replace(/^ing\./, "")).join(" + ")}</>}
        {row.code && (
          <>
            {" "}
            <Button className="btn-link" onPress={() => onChange({ ...row, code: null })}>
              Change
            </Button>
          </>
        )}
      </p>
    );
  }
  if (n.status === "needs_clinician_selection" && n.candidates.length > 0) {
    return (
      <fieldset className="mapping mapping-choose" id={`map-${row.id}`}>
        <legend>Which medicine did you mean? It is not checked until you choose.</legend>
        <div className="choices">
          {n.candidates.map((c) => {
            const id = c.product_id ?? c.ingredient_id;
            if (!id) return null;
            return (
              <Button key={id} className="btn" onPress={() => onChange({ ...row, code: id })}>
                {c.label}
              </Button>
            );
          })}
        </div>
      </fieldset>
    );
  }
  return (
    <p className="mapping mapping-bad" id={`map-${row.id}`} role="note">
      <span aria-hidden="true">✕ </span>Not recognised in the knowledge base — this medicine is not checked. Check the spelling or
      use the generic name.
    </p>
  );
}

export const DraftRowEditor = forwardRef<HTMLInputElement, DraftRowEditorProps>(function DraftRowEditor(
  { index, row, normalisation, onChange, onRemove },
  ref,
) {
  const p = rowProblems(row);
  const id = (f: string) => `${f}-${row.id}`;
  const set = <K extends keyof DraftRow>(k: K, v: DraftRow[K]) => onChange({ ...row, [k]: v, ...(k === "text" ? { code: null } : {}) });
  return (
    <fieldset className="draft-row">
      <legend>Order {index + 1}</legend>
      <div className="grid">
        <div className="field span-2">
          <label htmlFor={id("text")}>Medicine</label>
          <input
            ref={ref}
            id={id("text")}
            className="input"
            value={row.text}
            maxLength={256}
            autoComplete="off"
            aria-describedby={normalisation ? `map-${row.id}` : undefined}
            onChange={(e) => set("text", e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor={id("dose")}>Dose</label>
          <div className="inline">
            <input
              id={id("dose")}
              className="input input-num"
              inputMode="decimal"
              value={row.doseValue}
              aria-invalid={p.dose ? true : undefined}
              aria-describedby={p.dose ? id("dose-err") : undefined}
              onChange={(e) => set("doseValue", e.target.value)}
            />
            <select aria-label="Dose unit" className="input" value={row.doseUnit} onChange={(e) => set("doseUnit", e.target.value)}>
              {DOSE_UNITS.map((u) => (
                <option key={u} value={u}>
                  {DOSE_UNIT_LABEL[u]}
                </option>
              ))}
            </select>
          </div>
          {p.dose && (
            <p className="field-error" id={id("dose-err")}>
              {p.dose}
            </p>
          )}
        </div>
        <div className="field">
          <span className="field-label" id={id("freq-label")}>
            Frequency
          </span>
          <div className="inline" role="group" aria-labelledby={id("freq-label")}>
            <input
              aria-label="Times"
              className="input input-num"
              inputMode="numeric"
              value={row.frequency}
              aria-invalid={p.frequency ? true : undefined}
              aria-describedby={p.frequency ? id("freq-err") : undefined}
              onChange={(e) => set("frequency", e.target.value)}
            />
            <span>times per</span>
            <input aria-label="Period" className="input input-num" inputMode="decimal" value={row.period} onChange={(e) => set("period", e.target.value)} />
            <select aria-label="Period unit" className="input" value={row.periodUnit} onChange={(e) => set("periodUnit", e.target.value as PeriodUnit)}>
              <option value="h">hour(s)</option>
              <option value="d">day(s)</option>
              <option value="wk">week(s)</option>
            </select>
          </div>
          {p.frequency && (
            <p className="field-error" id={id("freq-err")}>
              {p.frequency}
            </p>
          )}
        </div>
        <div className="field">
          <label htmlFor={id("route")}>Route</label>
          <select id={id("route")} className="input" value={row.route} onChange={(e) => set("route", e.target.value)}>
            <option value="">Product default</option>
            {ROUTES.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        </div>
        <div className="field field-check">
          <input id={id("prn")} type="checkbox" checked={row.asNeeded} onChange={(e) => set("asNeeded", e.target.checked)} />
          <label htmlFor={id("prn")}>As needed (PRN)</label>
        </div>
        <div className="field span-2">
          <label htmlFor={id("ind")}>Indication codes (ICD-10 / SNOMED, optional)</label>
          <input
            id={id("ind")}
            className="input"
            value={row.indications}
            aria-invalid={p.indications ? true : undefined}
            aria-describedby={p.indications ? id("ind-err") : undefined}
            onChange={(e) => set("indications", e.target.value)}
          />
          {p.indications && (
            <p className="field-error" id={id("ind-err")}>
              {p.indications}
            </p>
          )}
        </div>
      </div>
      <MappingStatus row={row} n={normalisation} onChange={onChange} />
      <Button className="btn btn-quiet" onPress={onRemove}>
        Remove order {index + 1}
      </Button>
    </fieldset>
  );
});
