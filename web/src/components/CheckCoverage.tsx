/** Per-check status with reasons: every PARTIAL / NOT_PERFORMED check is visible with why. */
import type { CheckResponse } from "../api/client";
import { coverage } from "../lib/coverage";
import { CHECK_STATUS_LABEL } from "../lib/format";

const GLYPH: Record<string, string> = { performed: "✓", partial: "◐", not_performed: "✕" };

export function CheckCoverage({ res }: { res: CheckResponse }) {
  const cov = coverage(res);
  const summary = `${cov.performed.length} performed · ${cov.partial.length} partly performed · ${cov.notPerformed.length} not performed`;
  return (
    <details className="coverage" open={cov.notPerformed.length > 0}>
      <summary>
        Checks run: <span>{summary}</span>
      </summary>
      <table className="table">
        <caption className="visually-hidden">Status of each medication-safety check</caption>
        <thead>
          <tr>
            <th scope="col">Check</th>
            <th scope="col">Status</th>
            <th scope="col">Reasons and notes</th>
          </tr>
        </thead>
        <tbody>
          {res.checks.map((c) => (
            <tr key={c.code} className={`status-${c.status}`}>
              <th scope="row">
                {c.code} {c.name}
              </th>
              <td>
                <span aria-hidden="true">{GLYPH[c.status]} </span>
                {CHECK_STATUS_LABEL[c.status]}
              </td>
              <td>
                {c.reasons.length + c.notes.length === 0 ? (
                  "—"
                ) : (
                  <ul className="plain">
                    {c.reasons.map((r) => (
                      <li key={`r-${r}`}>{r}</li>
                    ))}
                    {c.notes.map((n) => (
                      <li key={`n-${n}`} className="muted">
                        {n}
                      </li>
                    ))}
                  </ul>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}
