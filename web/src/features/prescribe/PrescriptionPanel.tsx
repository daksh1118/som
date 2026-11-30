/**
 * Prescription panel: draft orders on the left, live medication-safety results on the right.
 *
 * The check re-runs (debounced) whenever the orders change. While a re-check is running the
 * previous result stays visible but is explicitly marked as out of date. If the service is
 * unavailable the panel says so; it never shows "no problems" in that case, and it never
 * blocks the clinician from continuing to prescribe in the EHR.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "react-aria-components";
import { useNavigate } from "react-router";
import { useLiveCheck, useUiConfig } from "../../api/queries";
import { useApp } from "../../app/context";
import { ErrorNotice, Loading, SyntheticNotice } from "../../components/common";
import { headline } from "../../lib/coverage";
import { buildRequest, emptyRow, rowFromExtracted, type DraftRow } from "../../lib/drafts";
import { AlertsPanel } from "../alerts/AlertsPanel";
import { DraftRowEditor } from "./DraftOrderEditor";
import { FreeTextExtract } from "./FreeTextExtract";

export const CHECK_DEBOUNCE_MS = 600;

export function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export function PrescriptionPanel() {
  const { patientId } = useApp();
  const navigate = useNavigate();
  const config = useUiConfig();
  const counter = useRef(1);
  const nextId = () => `o${counter.current++}`;
  const [rows, setRows] = useState<DraftRow[]>(() => [emptyRow("o0")]);
  const inputs = useRef(new Map<string, HTMLInputElement>());
  const request = useMemo(() => (patientId ? buildRequest(patientId, rows) : null), [patientId, rows]);
  const debounced = useDebounced(request, CHECK_DEBOUNCE_MS);
  const check = useLiveCheck(debounced);
  const res = check.data;
  const outOfDate = check.isPlaceholderData || check.isFetching || JSON.stringify(request) !== JSON.stringify(debounced);
  const normalisation = new Map((res?.normalisation ?? []).map((n) => [n.draft_id, n]));
  const reasons = config.data?.override_reasons ?? [];

  if (!patientId) {
    return (
      <div className="notice notice-warning" role="alert">
        No patient is selected. Open this app from a patient's record in the EHR.
      </div>
    );
  }

  function focusDrafts(entryIds: string[]) {
    const first = entryIds[0]?.replace(/^draft:/, "");
    if (first) inputs.current.get(first)?.focus();
  }

  return (
    <div className="prescribe">
      <section aria-labelledby="orders-title" className="pane">
        <h2 id="orders-title">Orders being written</h2>
        <FreeTextExtract
          onConfirm={(drafts) => setRows((rs) => [...rs.filter((r) => r.text.trim() || r.code), ...drafts.map((d) => rowFromExtracted(nextId(), d))])}
        />
        {rows.map((row, i) => (
          <DraftRowEditor
            key={row.id}
            ref={(el) => {
              if (el) inputs.current.set(row.id, el);
              else inputs.current.delete(row.id);
            }}
            index={i}
            row={row}
            normalisation={normalisation.get(row.id)}
            onChange={(r) => setRows((rs) => rs.map((x) => (x.id === row.id ? r : x)))}
            onRemove={() => setRows((rs) => rs.filter((x) => x.id !== row.id))}
          />
        ))}
        <Button className="btn" onPress={() => setRows((rs) => [...rs, emptyRow(nextId())])}>
          Add another order
        </Button>
      </section>

      <section aria-labelledby="results-title" className="pane" aria-busy={check.isFetching}>
        <h2 id="results-title">Medication safety</h2>
        {res?.kb.synthetic && <SyntheticNotice />}
        <p className="visually-hidden" aria-live="polite" role="status">
          {check.isFetching ? "Checking orders." : res ? headline(res).title : ""}
        </p>
        {check.isError ? (
          <ErrorNotice error={check.error} what="check" />
        ) : !res ? (
          <Loading label="Checking the medication list" />
        ) : (
          <>
            {outOfDate && (
              <p className="notice notice-info" role="note">
                Re-checking — the results below are for the previous version of the orders.
              </p>
            )}
            <div className={outOfDate ? "stale" : undefined}>
              <AlertsPanel
                res={res}
                reasons={reasons}
                onOpenDetail={(fid) => void navigate(`/checks/${res.id}/findings/${encodeURIComponent(fid)}`)}
                onModify={focusDrafts}
              />
            </div>
          </>
        )}
      </section>
    </div>
  );
}
