/**
 * Alert detail: the finding as the rule engine produced it (source, rule, KB release, evidence
 * label per medicine, KB details) and a streamed plain-language explanation (S8).
 *
 * The explanation is clearly attributed: verified model output or a standard template. It is
 * rendered as plain text, and the rule-engine facts above it remain the authority.
 */
import { useState } from "react";
import { Link, useParams } from "react-router";
import type { CheckResponse, Explanation } from "../../api/client";
import { useStoredCheck, useUiConfig } from "../../api/queries";
import { ActivityBadge, ErrorNotice, Loading, SeverityBadge, SyntheticNotice, TierBadge } from "../../components/common";
import { alertViews } from "../../lib/coverage";
import { formatDateTime, humanise } from "../../lib/format";
import { AlertCard } from "./AlertCard";
import { useExplanations } from "./useExplanations";

const LANGUAGE_LABEL: Record<string, string> = { en: "English", hi: "हिन्दी (Hindi)", hinglish: "Hinglish" };

function DetailValue({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "") return <>—</>;
  if (Array.isArray(value)) return <>{value.map(String).join(", ")}</>;
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") return <>{String(value)}</>;
  return <code>{JSON.stringify(value)}</code>;
}

export function ExplanationView({ exp, pending, error }: { exp: Explanation | undefined; pending: boolean; error: unknown }) {
  if (error) return <ErrorNotice error={error} what="the explanation" />;
  if (!exp) return pending ? <Loading label="Preparing explanation" /> : <p className="muted">No explanation is available for this alert.</p>;
  return (
    <div className="explanation" lang={exp.language === "hi" ? "hi" : exp.language === "hinglish" ? "hi-Latn" : "en"}>
      <p className="badge explanation-source">
        {exp.source === "llm" ? "AI-written explanation, checked against the alert data" : "Standard explanation (template)"}
      </p>
      <p>
        <strong>{exp.summary}</strong>
      </p>
      <p>{exp.rationale}</p>
      {exp.management && (
        <p>
          <span className="label">Management note:</span> {exp.management}
        </p>
      )}
      <p className="muted">
        Explanations restate the alert above in plain language. They do not add clinical facts; if they differ, the alert data
        applies.
      </p>
    </div>
  );
}

export function FindingDetail({ res, findingId }: { res: CheckResponse; findingId: string }) {
  const config = useUiConfig();
  const [language, setLanguage] = useState("en");
  const views = alertViews(res);
  const view = views.find((v) => v.finding.id === findingId);
  const explanations = useExplanations(res.persisted ? res.id : undefined, language, view !== undefined);
  if (!view) return <ErrorNotice error={null} what="this alert (it is not part of this check result)" />;
  const { finding, alert } = view;
  const meds = new Map(res.medications.map((m) => [m.entry_id, m]));
  const details = finding.details ?? {};
  return (
    <article className="detail" aria-labelledby="detail-title">
      <h2 id="detail-title">{finding.summary}</h2>
      <div className="badges">
        <SeverityBadge severity={alert.final_severity} />
        <TierBadge tier={alert.tier} />
      </div>
      {res.kb.synthetic && <SyntheticNotice />}
      <dl className="facts">
        <dt>Check</dt>
        <dd>
          {finding.check_code} · {res.checks.find((c) => c.code === finding.check_code)?.name}
        </dd>
        <dt>Severity</dt>
        <dd>
          {alert.final_severity}
          {alert.modifiers.length > 0 && ` (base ${alert.base_severity}; raised by ${alert.modifiers.join(", ")})`}
        </dd>
        <dt>Rule</dt>
        <dd>
          <code>{finding.rule_ref}</code>
        </dd>
        <dt>Source</dt>
        <dd>{finding.source_ref}</dd>
        <dt>Knowledge base</dt>
        <dd>
          {res.kb.version}
          {res.kb.synthetic ? " (synthetic)" : ""} · checksum <code>{res.kb.checksum.slice(0, 12)}</code>
        </dd>
        <dt>Checked</dt>
        <dd>
          {formatDateTime(res.as_of)} · engine {res.engine_version}
        </dd>
      </dl>
      <h3>Medicines and evidence</h3>
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Medicine</th>
            <th scope="col">Status and evidence</th>
            <th scope="col">KB mapping</th>
          </tr>
        </thead>
        <tbody>
          {finding.medicines.map((m) => {
            const mv = meds.get(m.entry_id);
            return (
              <tr key={m.entry_id}>
                <th scope="row">{m.display}</th>
                <td>
                  <ActivityBadge activity={m.activity} evidence={mv?.evidence} />
                </td>
                <td>{mv ? `${humanise(mv.resolution)}${mv.ingredient_ids.length ? `: ${mv.ingredient_ids.join(", ")}` : ""}` : "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {Object.keys(details).length > 0 && (
        <>
          <h3>Rule details</h3>
          <dl className="facts">
            {Object.entries(details).map(([k, v]) => (
              <div key={k} className="fact">
                <dt>{humanise(k)}</dt>
                <dd>
                  <DetailValue value={v} />
                </dd>
              </div>
            ))}
          </dl>
        </>
      )}
      <section aria-labelledby="exp-title" className="section">
        <h3 id="exp-title">Explanation</h3>
        <label htmlFor="exp-lang">Language</label>{" "}
        <select id="exp-lang" className="input" value={language} onChange={(e) => setLanguage(e.target.value)}>
          {(config.data?.languages ?? ["en", "hi", "hinglish"]).map((l) => (
            <option key={l} value={l}>
              {LANGUAGE_LABEL[l] ?? l}
            </option>
          ))}
        </select>
        {res.persisted ? (
          <ExplanationView
            exp={explanations.byFinding.get(finding.id)}
            pending={!explanations.done}
            error={explanations.error}
          />
        ) : (
          <p className="muted">Explanations need a recorded result; this one was not recorded.</p>
        )}
      </section>
      <h3>Actions</h3>
      <AlertCard view={view} res={res} reasons={config.data?.override_reasons ?? []} />
    </article>
  );
}

export function AlertDetailPage() {
  const { checkId = "", findingId = "" } = useParams();
  const stored = useStoredCheck(checkId);
  return (
    <div>
      <p>
        <Link to="/">← Back to prescription</Link>
      </p>
      {stored.isError ? (
        <ErrorNotice error={stored.error} what="the check result" />
      ) : stored.data ? (
        <FindingDetail res={stored.data} findingId={findingId} />
      ) : (
        <Loading label="Loading alert" />
      )}
    </div>
  );
}
