/**
 * Patient medication timeline: each reconciled medicine (S5 label + evidence) with the dated
 * records behind it. Prescriptions are drawn to their validity end, dispenses to the end of
 * their supply plus the grace period (the window the label used), statements as points.
 *
 * The chart is a visual aid; the table below it carries the same information for screen
 * readers and keyboard users (WCAG 1.1.1), so the chart itself is aria-hidden.
 */
import { useApp } from "../../app/context";
import type { MedicationTimeline, Schemas } from "../../api/client";
import { useTimeline } from "../../api/queries";
import { ActivityBadge, Banners, ErrorNotice, Loading, SyntheticNotice } from "../../components/common";
import { formatDate } from "../../lib/format";

type Rec = Schemas["TimelineRecordView"];

const DAY = 86_400_000;
const LABEL_W = 230;
const PLOT_W = 720;
const ROW_H = 34;
const MAX_SPAN_DAYS = 730;

export const SOURCE_LABEL: Record<Rec["source"], string> = {
  request: "Prescription",
  dispense: "Dispense",
  statement: "Patient-reported",
};

export const CLASS_LABEL: Record<Rec["classification"], string> = {
  positive: "supports current use",
  terminal: "ended",
  indeterminate: "inconclusive",
};

export interface Bar {
  start: number;
  end: number;
  point: boolean;
}

/** Time extent of one record, in epoch ms; undated records have none. */
export function extent(r: Rec, asOf: number): Bar | null {
  if (!r.date) return null;
  const start = Date.parse(r.date);
  if (r.source === "request") {
    const end = r.validity_end ? Date.parse(r.validity_end) : r.status === "active" ? asOf : start;
    return { start, end: Math.max(end, start), point: end <= start };
  }
  if (r.source === "dispense" && r.covered_until) return { start, end: Date.parse(r.covered_until), point: false };
  return { start, end: start, point: true };
}

export function domain(tl: MedicationTimeline): [number, number] {
  const asOf = Date.parse(tl.as_of);
  let min = asOf - 90 * DAY;
  for (const m of tl.medicines) for (const r of m.records) {
    const e = extent(r, asOf);
    if (e) min = Math.min(min, e.start);
  }
  return [Math.max(min, asOf - MAX_SPAN_DAYS * DAY), asOf + 14 * DAY];
}

function Chart({ tl }: { tl: MedicationTimeline }) {
  const asOf = Date.parse(tl.as_of);
  const [d0, d1] = domain(tl);
  const x = (t: number) => LABEL_W + ((Math.min(Math.max(t, d0), d1) - d0) / (d1 - d0)) * PLOT_W;
  const height = tl.medicines.length * ROW_H + 40;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => d0 + f * (d1 - d0));
  return (
    <svg className="timeline-chart" viewBox={`0 0 ${LABEL_W + PLOT_W + 10} ${height}`} aria-hidden="true" focusable="false">
      {ticks.map((t) => (
        <g key={t}>
          <line x1={x(t)} x2={x(t)} y1={0} y2={height - 24} className="grid-line" />
          <text x={x(t)} y={height - 8} className="tick" textAnchor="middle">
            {formatDate(new Date(t).toISOString())}
          </text>
        </g>
      ))}
      <line x1={x(asOf)} x2={x(asOf)} y1={0} y2={height - 24} className="now-line" />
      {tl.medicines.map((m, i) => {
        const y = i * ROW_H + 8;
        return (
          <g key={m.entry_id}>
            <text x={4} y={y + 16} className="row-label">
              {m.display.length > 28 ? `${m.display.slice(0, 27)}…` : m.display}
            </text>
            {m.records.map((r) => {
              const e = extent(r, asOf);
              if (!e) return null;
              const cls = `mark src-${r.source} cls-${r.classification}`;
              const tip = (
                <title>{`${m.display} — ${SOURCE_LABEL[r.source]} ${formatDate(r.date)}${e.point ? "" : ` to ${formatDate(new Date(e.end).toISOString())}`} (${r.status}, ${CLASS_LABEL[r.classification]})`}</title>
              );
              return e.point ? (
                <circle key={r.reference} cx={x(e.start)} cy={y + 12} r={6} className={cls}>
                  {tip}
                </circle>
              ) : (
                <rect key={r.reference} x={x(e.start)} y={y + (r.source === "request" ? 4 : 13)} width={Math.max(x(e.end) - x(e.start), 4)} height={8} rx={4} className={cls}>
                  {tip}
                </rect>
              );
            })}
          </g>
        );
      })}
    </svg>
  );
}

export function TimelineView({ tl }: { tl: MedicationTimeline }) {
  return (
    <>
      {tl.kb_synthetic && <SyntheticNotice />}
      <Banners banners={tl.banners} />
      <p className="muted">
        As of {formatDate(tl.as_of)}. Dispenses count as current until their supply runs out plus a {tl.grace_days}-day grace period.
        Labels are the same ones a medication-safety check uses.
      </p>
      {tl.medicines.length === 0 ? (
        <p>{tl.history_available ? "No medication records on file." : "No medication records could be fetched."}</p>
      ) : (
        <>
          <figure className="timeline">
            <Chart tl={tl} />
            <figcaption className="legend">
              <span className="key key-request" aria-hidden="true" /> prescription{" "}
              <span className="key key-dispense" aria-hidden="true" /> dispense (supply + grace){" "}
              <span className="key key-statement" aria-hidden="true" /> patient-reported{" "}
              <span className="key key-terminal" aria-hidden="true" /> ended · the vertical line is today. Full details in the
              table below.
            </figcaption>
          </figure>
          <table className="table">
            <caption>Medicines and the records behind each status</caption>
            <thead>
              <tr>
                <th scope="col">Medicine</th>
                <th scope="col">Status</th>
                <th scope="col">Record</th>
                <th scope="col">Date</th>
                <th scope="col">Until</th>
                <th scope="col">Record status</th>
              </tr>
            </thead>
            <tbody>
              {tl.medicines.flatMap((m) =>
                m.records.map((r, j) => (
                  <tr key={`${m.entry_id}-${r.reference}`}>
                    {j === 0 && (
                      <>
                        <th scope="rowgroup" rowSpan={m.records.length}>
                          {m.display}
                          {m.resolution !== "resolved" && <span className="muted"> (not mapped to the KB)</span>}
                        </th>
                        <td rowSpan={m.records.length}>
                          <ActivityBadge activity={m.activity} evidence={m.evidence} />
                        </td>
                      </>
                    )}
                    <td>{SOURCE_LABEL[r.source]}</td>
                    <td>{formatDate(r.date)}</td>
                    <td>{formatDate(r.source === "dispense" ? r.covered_until : r.validity_end)}</td>
                    <td>
                      {r.status} — {CLASS_LABEL[r.classification]}
                    </td>
                  </tr>
                )),
              )}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

export function TimelinePage() {
  const { patientId } = useApp();
  const q = useTimeline(patientId);
  return (
    <section aria-labelledby="tl-title">
      <h2 id="tl-title">Medication timeline</h2>
      {!patientId ? (
        <div className="notice notice-warning" role="alert">
          No patient is selected. Open this app from a patient's record in the EHR.
        </div>
      ) : q.isError ? (
        <ErrorNotice error={q.error} what="the medication timeline" />
      ) : q.data ? (
        <TimelineView tl={q.data} />
      ) : (
        <Loading label="Loading medication history" />
      )}
    </section>
  );
}
