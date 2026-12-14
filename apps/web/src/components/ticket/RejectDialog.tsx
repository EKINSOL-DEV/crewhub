/* Reject a ticket (CL-89): the reason dialog. A composition of the existing `card-dialog` (a native modal <dialog> around a Card),
   a Field textarea and Buttons; no new primitive. The reason is required (1-280 characters); Reject sends `status: done` with
   `resolution: rejected` through the shared quick actions, so the caches, the toast and the 409 handling are those of every
   other quick action. `useRejectDialog` is what a card, a row and the property panel mount: `ask(target)` opens it, `dialog`
   goes once into the tree (the context menu unmounts when it closes, the dialog must not). */
import { useId, useState, type ReactNode } from "react";
import { MAX_REASON } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card, Field, useCardDialog } from "../primitives";
import { useTicketActions, useTicketBusy, type ActionTarget } from "./actions";

export function RejectDialog({ target, onClose }: { target: ActionTarget; onClose: () => void }) {
  const { t } = useT();
  const actions = useTicketActions();
  const busy = useTicketBusy(target.id);
  const titleId = useId();
  const [reason, setReason] = useState("");
  const [sent, setSent] = useState(false);
  const [tried, setTried] = useState(false); // an empty reason is "required" only once Reject was pressed
  const dialog = useCardDialog({ onClose });
  const clean = reason.trim();
  const ok = clean.length >= 1 && clean.length <= MAX_REASON;
  const submit = async () => {
    if (busy || sent) return;
    if (!ok) {
      setTried(true);
      return;
    }
    setSent(true);
    if (await actions.reject(target, clean)) onClose();
    else setSent(false);
  };
  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby={titleId}>
      <Card>
        <Card.Header title={t("ticket.reject.title", { key: target.key })} titleId={titleId} />
        <Card.Body>
          <form className="stack" onSubmit={(e) => { e.preventDefault(); void submit(); }}>
            <p className="muted">{t("ticket.reject.text")}</p>
            <Field
              control="textarea"
              label={t("ticket.reject.reason")}
              hint={t("ticket.reject.hint", { n: clean.length, max: MAX_REASON })}
              value={reason}
              maxLength={MAX_REASON * 2}
              rows={3}
              aria-required="true"
              autoFocus
              error={clean.length > MAX_REASON ? t("ticket.reject.tooLong", { n: clean.length, max: MAX_REASON }) : tried && clean.length === 0 ? t("ticket.reject.required") : undefined}
              onChange={(e) => setReason(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); void submit(); } }}
            />
            <div className="notice-actions">
              <Button type="button" onClick={onClose}>{t("common.cancel")}</Button>
              <Button type="submit" variant="danger" disabled={busy || sent}>{t("ticket.reject.confirm")}</Button>
            </div>
          </form>
        </Card.Body>
      </Card>
    </dialog>
  );
}

/** `ask(target)` opens the dialog for a ticket; mount `dialog` once next to whatever asks. */
export function useRejectDialog(): { ask: (target: ActionTarget) => void; dialog: ReactNode } {
  const [target, setTarget] = useState<ActionTarget | null>(null);
  return {
    ask: setTarget,
    dialog: target ? <RejectDialog key={target.id} target={target} onClose={() => setTarget(null)} /> : null,
  };
}
