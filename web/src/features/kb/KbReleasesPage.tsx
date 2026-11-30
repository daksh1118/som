/**
 * KB release manager: list releases with their last gate evaluation, import a bundle as a
 * draft, activate (pharmacist; four-eyes; the golden clinical suite must pass) and retire.
 *
 * The UI explains the rules, but the server enforces them; a refused action shows the
 * server's reasons (e.g. failed golden cases) verbatim.
 */
import { useId, useState, type ChangeEvent } from "react";
import { Button, Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import type { ReleaseView, Schemas } from "../../api/client";
import { useActivateRelease, useImportRelease, useMe, useReleases, useRetireRelease } from "../../api/queries";
import { ErrorNotice, Loading } from "../../components/common";
import { formatDateTime } from "../../lib/format";

type Bundle = Schemas["ReleaseImport"];

export interface ParsedBundle {
  bundle: Bundle;
  counts: [string, number][];
}

/** Light client-side shape check before upload (the server re-validates everything). */
export function parseBundle(text: string): ParsedBundle {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    throw new Error("The file is not valid JSON.");
  }
  if (typeof raw !== "object" || raw === null) throw new Error("The file is not a KB bundle.");
  const { manifest, content } = raw as { manifest?: unknown; content?: unknown };
  if (typeof manifest !== "object" || manifest === null || typeof (manifest as { version?: unknown }).version !== "string") {
    throw new Error("The bundle has no manifest with a version.");
  }
  if (typeof content !== "object" || content === null) throw new Error("The bundle has no content.");
  const counts = Object.entries(content as Record<string, unknown>).map(
    ([k, v]) => [k, Array.isArray(v) ? v.length : 0] as [string, number],
  );
  return { bundle: raw as Bundle, counts };
}

/** File → text via FileReader (supported by every target browser and by the test DOM). */
export function readText(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(typeof r.result === "string" ? r.result : "");
    r.onerror = () => reject(new Error("The file could not be read."));
    r.readAsText(file);
  });
}

function ImportRelease() {
  const fileId = useId();
  const [parsed, setParsed] = useState<ParsedBundle | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const imp = useImportRelease();

  async function onFile(e: ChangeEvent<HTMLInputElement>) {
    setParsed(null);
    setParseError(null);
    imp.reset();
    const f = e.target.files?.[0];
    if (!f) return;
    try {
      setParsed(parseBundle(await readText(f)));
    } catch (err) {
      setParseError(err instanceof Error ? err.message : "The file could not be read.");
    }
  }

  return (
    <section aria-labelledby="import-title" className="section">
      <h3 id="import-title">Import a release</h3>
      <p className="muted">Imports a complete bundle (manifest + content) as a draft. The server verifies integrity and computes the checksum.</p>
      <label htmlFor={fileId}>Bundle file (JSON)</label>{" "}
      <input id={fileId} type="file" accept="application/json,.json" onChange={(e) => void onFile(e)} />
      {parseError && (
        <p className="notice notice-danger" role="alert">
          {parseError}
        </p>
      )}
      {parsed && (
        <div className="import-preview">
          <p>
            Version <strong>{parsed.bundle.manifest.version}</strong>
            {parsed.bundle.manifest.synthetic && <strong> · SYNTHETIC — NOT FOR CLINICAL USE</strong>} · source{" "}
            {parsed.bundle.manifest.source_name} {parsed.bundle.manifest.source_version}
          </p>
          <ul className="plain counts">
            {parsed.counts.map(([k, n]) => (
              <li key={k}>
                {k}: {n}
              </li>
            ))}
          </ul>
          <Button className="btn btn-primary" isDisabled={imp.isPending} onPress={() => imp.mutate(parsed.bundle)}>
            {imp.isPending ? "Importing…" : "Import as draft"}
          </Button>
        </div>
      )}
      {imp.isError && <ErrorNotice error={imp.error} what="the import" />}
      {imp.isSuccess && (
        <p role="status" className="notice notice-ok">
          Imported as draft. Checksum <code>{imp.data.checksum.slice(0, 16)}…</code>. A different pharmacist must activate it.
        </p>
      )}
    </section>
  );
}

function Gates({ r }: { r: ReleaseView }) {
  if (r.gates.length === 0) return <span className="muted">Not evaluated</span>;
  return (
    <ul className="plain">
      {r.gates.map((g) => (
        <li key={g.gate}>
          <span aria-hidden="true">{g.passed ? "✓ " : "✕ "}</span>
          {g.gate}: {g.passed ? "passed" : "failed"}
          <span className="muted"> — {g.detail}</span>
        </li>
      ))}
      <li className="muted">{formatDateTime(r.gates_evaluated_at)}</li>
    </ul>
  );
}

function ConfirmRetire({ r, onCancel, onConfirm }: { r: ReleaseView; onCancel: () => void; onConfirm: () => void }) {
  return (
    <ModalOverlay isOpen isDismissable onOpenChange={(o) => !o && onCancel()} className="modal-overlay">
      <Modal className="modal">
        <Dialog className="dialog" role="alertdialog">
          <Heading slot="title">Retire release {r.version}?</Heading>
          {r.status === "active" ? (
            <p className="notice notice-danger">
              This is the active release. Until another release is activated, medication-safety checks will be unavailable and
              clinicians will see "Medication safety check unavailable".
            </p>
          ) : (
            <p>The draft will no longer be available for activation.</p>
          )}
          <p>Retiring cannot be undone.</p>
          <div className="actions">
            <Button className="btn" onPress={onCancel}>
              Cancel
            </Button>
            <Button className="btn btn-danger" onPress={onConfirm}>
              Retire {r.version}
            </Button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}

export function KbReleasesPage() {
  const me = useMe();
  const releases = useReleases();
  const activate = useActivateRelease();
  const retire = useRetireRelease();
  const [retiring, setRetiring] = useState<ReleaseView | null>(null);
  const roles = new Set(me.data?.roles ?? []);
  const isPharmacist = roles.has("pharmacist");
  const canManage = isPharmacist || roles.has("admin");

  return (
    <section aria-labelledby="kb-title">
      <h2 id="kb-title">Knowledge-base releases</h2>
      <p className="muted">
        Activation requires a pharmacist who did not import the release, and the golden clinical test suite must pass. Activating
        a release retires the current one.
      </p>
      {activate.isError && <ErrorNotice error={activate.error} what="the activation" />}
      {activate.isSuccess && (
        <p role="status" className="notice notice-ok">
          Release activated. Running services load it automatically.
        </p>
      )}
      {retire.isError && <ErrorNotice error={retire.error} what="the retirement" />}
      {releases.isError ? (
        <ErrorNotice error={releases.error} what="the releases" />
      ) : !releases.data ? (
        <Loading label="Loading releases" />
      ) : releases.data.length === 0 ? (
        <p>No releases have been imported.</p>
      ) : (
        <table className="table">
          <caption className="visually-hidden">KB releases, newest first</caption>
          <thead>
            <tr>
              <th scope="col">Version</th>
              <th scope="col">Status</th>
              <th scope="col">Source</th>
              <th scope="col">Imported / approved</th>
              <th scope="col">Activation gates</th>
              <th scope="col">Actions</th>
            </tr>
          </thead>
          <tbody>
            {releases.data.map((r) => {
              const ownImport = me.data?.user_id === r.imported_by;
              return (
                <tr key={r.id}>
                  <th scope="row">
                    {r.version}
                    {r.synthetic && <span className="badge badge-synthetic">Synthetic</span>}
                    <div className="muted">
                      <code>{r.checksum.slice(0, 12)}</code>
                    </div>
                  </th>
                  <td>
                    <span className={`badge rel-${r.status}`}>{r.status}</span>
                    <div className="muted">
                      {r.status === "active" && `since ${formatDateTime(r.activated_at)}`}
                      {r.status === "retired" && `on ${formatDateTime(r.retired_at)}`}
                    </div>
                  </td>
                  <td>
                    {r.source_name} {r.source_version}
                  </td>
                  <td>
                    {r.imported_by} · {formatDateTime(r.loaded_at)}
                    {r.approved_by && <div>approved by {r.approved_by}</div>}
                  </td>
                  <td>
                    <Gates r={r} />
                  </td>
                  <td>
                    {r.status === "draft" && isPharmacist && (
                      <>
                        <Button
                          className="btn btn-primary"
                          isDisabled={ownImport || activate.isPending}
                          onPress={() => activate.mutate(r.id)}
                          aria-describedby={ownImport ? `own-${r.id}` : undefined}
                        >
                          {activate.isPending && activate.variables === r.id ? "Running gates…" : "Activate"}
                        </Button>
                        {ownImport && (
                          <p id={`own-${r.id}`} className="muted">
                            You imported this release; another pharmacist must activate it.
                          </p>
                        )}
                      </>
                    )}
                    {r.status !== "retired" && canManage && (
                      <Button className="btn" onPress={() => setRetiring(r)} isDisabled={retire.isPending}>
                        Retire…
                      </Button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {canManage && <ImportRelease />}
      {retiring && (
        <ConfirmRetire
          r={retiring}
          onCancel={() => setRetiring(null)}
          onConfirm={() => {
            retire.mutate(retiring.id);
            setRetiring(null);
          }}
        />
      )}
    </section>
  );
}
