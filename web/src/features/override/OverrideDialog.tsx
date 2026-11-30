/**
 * Override dialog (S10): a coded reason is required; "other" also requires a comment.
 * The idempotency key is fixed when the dialog opens, so a retried submission is recorded once.
 */
import { useState, type SyntheticEvent } from "react";
import { Button, Dialog, Heading, Label, Modal, ModalOverlay, RadioButton, RadioField, RadioGroup, TextArea, TextField } from "react-aria-components";
import type { Finding, Schemas } from "../../api/client";
import { newIdempotencyKey, useFindingAction } from "../../api/queries";
import { ErrorNotice } from "../../components/common";

type Reason = Schemas["OverrideReason"];

export interface OverrideDialogProps {
  checkId: string;
  finding: Finding;
  reasons: readonly Reason[];
  onClose: () => void;
  onRecorded: (reasonCode: string) => void;
}

const MAX_COMMENT = 2000;

export function OverrideDialog({ checkId, finding, reasons, onClose, onRecorded }: OverrideDialogProps) {
  const [reason, setReason] = useState<string>("");
  const [comment, setComment] = useState("");
  const [touched, setTouched] = useState(false);
  const [key] = useState(newIdempotencyKey);
  const action = useFindingAction();
  const selected = reasons.find((r) => r.code === reason);
  const needsComment = selected?.requires_comment === true;
  const problems: string[] = [];
  if (!reason) problems.push("Choose a reason for the override.");
  if (needsComment && !comment.trim()) problems.push("A comment is required for this reason.");

  function submit(e: SyntheticEvent<HTMLFormElement>) {
    e.preventDefault();
    setTouched(true);
    if (problems.length > 0) return;
    action.mutate(
      { checkId, findingId: finding.id, action: "override", reasonCode: reason, comment, idempotencyKey: key },
      { onSuccess: () => onRecorded(reason) },
    );
  }

  return (
    <ModalOverlay isOpen isDismissable={!action.isPending} onOpenChange={(open) => !open && onClose()} className="modal-overlay">
      <Modal className="modal">
        <Dialog className="dialog" aria-describedby="override-finding">
          <form onSubmit={submit} noValidate>
            <Heading slot="title">Override alert</Heading>
            <p id="override-finding" className="dialog-finding">
              {finding.summary}
            </p>
            <p className="muted">
              The alert stays in the audit record. The same alert will be hidden for you for this patient for a limited period.
            </p>
            <RadioGroup value={reason} onChange={setReason} isRequired className="field">
              <Label className="field-label">Reason</Label>
              {reasons.map((r) => (
                <RadioField key={r.code} value={r.code}>
                  <RadioButton className="radio">{r.display}</RadioButton>
                </RadioField>
              ))}
            </RadioGroup>
            <TextField value={comment} onChange={setComment} isRequired={needsComment} maxLength={MAX_COMMENT} className="field">
              <Label className="field-label">Comment{needsComment ? " (required)" : " (optional)"}</Label>
              <TextArea rows={3} className="input" />
            </TextField>
            {touched && problems.length > 0 && (
              <ul className="notice notice-danger" role="alert">
                {problems.map((p) => (
                  <li key={p}>{p}</li>
                ))}
              </ul>
            )}
            {action.isError && <ErrorNotice error={action.error} what="the override" />}
            <div className="actions">
              <Button type="submit" className="btn btn-primary" isDisabled={action.isPending}>
                {action.isPending ? "Recording…" : "Record override"}
              </Button>
              <Button className="btn" onPress={onClose} isDisabled={action.isPending}>
                Cancel
              </Button>
            </div>
          </form>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
