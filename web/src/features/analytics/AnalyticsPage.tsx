/**
 * Override analytics: per rule (check + kind) and department, how often alerts were shown and
 * what clinicians did. A high override rate is a signal for pharmacist review of the rule or
 * its tiering (alert fatigue is a defect), not a judgement on individual clinicians.
 */
import { useMemo, useState } from "react";
import type { Schemas } from "../../api/client";
import { useOverrideAnalytics } from "../../api/queries";
import { ErrorNotice, Loading } from "../../components/common";
import { humanise } from "../../lib/format";

type Row = Schemas["OverrideAnalyticsRow"];
type SortKey = "rate" | "shown" | "rule";

const DAY = 86_400_000;

export function toDateInput(d: Date): string {
  return d.toISOString().slice(0, 10);
}

/** Inclusive date range → [since, until) ISO instants in UTC. */
export function rangeToQuery(from: string, to: string): { since: string; until: string } | null {
  const a = Date.parse(`${from}T00:00:00Z`);
  const b = Date.parse(`${to}T00:00:00Z`) + DAY;
  if (Number.isNaN(a) || Number.isNaN(b) || a >= b) return null;
  return { since: new Date(a).toISOString(), until: new Date(b).toISOString() };
}

export function totals(rows: readonly Row[]) {
  const t = rows.reduce(
    (acc, r) => ({
      shown: acc.shown + r.shown,
      override: acc.override + r.override,
      accept: acc.accept + r.accept,
      modify: acc.modify + r.modify,
    }),
    { shown: 0, override: 0, accept: 0, modify: 0 },
  );
  const decided = t.override + t.accept + t.modify;
  return { ...t, decided, rate: decided ? t.override / decided : null };
}

export function pct(r: number | null | undefined): string {
  return r === null || r === undefined ? "—" : `${(r * 100).toFixed(1)}%`;
}

function sortRows(rows: readonly Row[], key: SortKey): Row[] {
  const out = [...rows];
  if (key === "rate") out.sort((a, b) => (b.override_rate ?? -1) - (a.override_rate ?? -1) || b.shown - a.shown);
  else if (key === "shown") out.sort((a, b) => b.shown - a.shown);
  else out.sort((a, b) => `${a.check_code}${a.kind}`.localeCompare(`${b.check_code}${b.kind}`));
  return out;
}

function Results({ since, until }: { since: string; until: string }) {
  const q = useOverrideAnalytics(since, until);
  const [sort, setSort] = useState<SortKey>("rate");
  const rows = useMemo(() => sortRows(q.data?.rows ?? [], sort), [q.data, sort]);
  if (q.isError) return <ErrorNotice error={q.error} what="override analytics" />;
  if (!q.data) return <Loading label="Loading analytics" />;
  if (rows.length === 0) return <p>No alerts were shown or acted on in this period.</p>;
  const t = totals(rows);
  return (
    <>
      <dl className="tiles">
        <div className="tile">
          <dt>Alerts shown</dt>
          <dd>{t.shown}</dd>
        </div>
        <div className="tile">
          <dt>Decisions recorded</dt>
          <dd>{t.decided}</dd>
        </div>
        <div className="tile">
          <dt>Overridden</dt>
          <dd>{t.override}</dd>
        </div>
        <div className="tile">
          <dt>Override rate</dt>
          <dd>{pct(t.rate)}</dd>
        </div>
      </dl>
      <div className="field inline">
        <label htmlFor="an-sort">Sort by</label>
        <select id="an-sort" className="input" value={sort} onChange={(e) => setSort(e.target.value as SortKey)}>
          <option value="rate">Override rate</option>
          <option value="shown">Alerts shown</option>
          <option value="rule">Rule</option>
        </select>
      </div>
      <table className="table analytics">
        <caption className="visually-hidden">Override analytics per rule and department</caption>
        <thead>
          <tr>
            <th scope="col">Rule</th>
            <th scope="col">Department</th>
            <th scope="col" className="num">Shown</th>
            <th scope="col" className="num">High priority</th>
            <th scope="col" className="num">Accepted</th>
            <th scope="col" className="num">Modified</th>
            <th scope="col" className="num">Overridden</th>
            <th scope="col">Override rate</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.check_code}-${r.kind}-${r.department ?? ""}`}>
              <th scope="row">
                {r.check_code} · {humanise(r.kind)}
              </th>
              <td>{r.department ?? "Not recorded"}</td>
              <td className="num">{r.shown}</td>
              <td className="num">{r.interruptive}</td>
              <td className="num">{r.accept}</td>
              <td className="num">{r.modify}</td>
              <td className="num">{r.override}</td>
              <td>
                <span className="rate">
                  <span className="rate-bar" aria-hidden="true">
                    <span style={{ width: `${((r.override_rate ?? 0) * 100).toFixed(1)}%` }} />
                  </span>
                  <span className="num">{pct(r.override_rate)}</span>
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted">Override rate = overridden ÷ all recorded decisions. "—" means no decisions were recorded.</p>
    </>
  );
}

export function AnalyticsPage({ today = new Date() }: { today?: Date }) {
  const [from, setFrom] = useState(() => toDateInput(new Date(today.getTime() - 29 * DAY)));
  const [to, setTo] = useState(() => toDateInput(today));
  const range = rangeToQuery(from, to);
  return (
    <section aria-labelledby="an-title">
      <h2 id="an-title">Override analytics</h2>
      <div className="filters" role="group" aria-label="Date range">
        <div className="field">
          <label htmlFor="an-from">From</label>
          <input id="an-from" type="date" className="input" value={from} onChange={(e) => setFrom(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="an-to">To</label>
          <input id="an-to" type="date" className="input" value={to} onChange={(e) => setTo(e.target.value)} />
        </div>
      </div>
      {range ? (
        <Results since={range.since} until={range.until} />
      ) : (
        <p className="notice notice-warning" role="alert">
          Choose a start date on or before the end date.
        </p>
      )}
    </section>
  );
}
