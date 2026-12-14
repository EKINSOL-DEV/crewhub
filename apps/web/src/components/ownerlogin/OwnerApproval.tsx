/* CL-246/269 C: the approval of the owner's terminal requests. A pending request takes PRECEDENCE over everything: it opens as the app's own modal dialog (`card-dialog`, a native <dialog>
   around a Card), so no drawer scrim, no Help dialog and no scrolling of the page can cover it, and it has no close button and no Escape: it leaves only by Approve, Decline, the request's
   expiry or the server saying it ended. Owner only: for anyone else nothing is asked and nothing is rendered.
   One request at a time, the OLDEST; the dialog is keyed by the request and the click carries that request's id, so "N more waiting" (text only) never lets Approve act on another one.
   WHAT IS SHOWN is the server's STORED card, whole: `Stored` renders the object recursively, every named property and array item as text, in the ORDER RECEIVED (`v` included, a field's
   extra properties, unknown keys where the server put them). The web only ADDS a readable date next to a stored date and the "unverified name" note next to the stored label and its flag;
   it writes no summary of what is asked. Every value is a React text node: no HTML, no markdown, no link made of a value. The Approve click is the owner's confirmation: no second click. */
import { useEffect, useId, useState } from "react";
import { ApiError } from "../../api/client";
import { useDecideOwnerRequest, usePendingOwnerRequests, type OwnerRequestOut } from "../../api/ownerLogin";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { formatMoment } from "../../lib/time";
import { useToast } from "../Toast";
import { Button, Card, useCardDialog } from "../primitives";
import "./ownerlogin.css";

const ISO = /^\d{4}-\d\d-\d\dT\d\d:\d\d/;

/** One stored value as text, recursively, in the order received. `path` names where it sits (for the two notes). */
export function Stored({ value, path = [] }: { value: unknown; path?: string[] }) {
  const { t, lang } = useT();
  if (Array.isArray(value)) {
    return value.length === 0 ? <span>[]</span> : <ol className="owner-card-list">{value.map((v, i) => <li key={i}><Stored value={v} path={[...path, String(i)]} /></li>)}</ol>;
  }
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return entries.length === 0 ? <span>{"{}"}</span> : (
      <dl className="owner-card-facts">
        {entries.map(([k, v]) => {
          const here = [...path, k].join(".");
          return <div key={k}><dt>{k}</dt><dd><Stored value={v} path={[...path, k]} />{here === "terminal.label" || here === "terminal.labelUnverified" ? <span className="subtle"> ({t("owner.card.unverified")})</span> : null}</dd></div>;
        })}
      </dl>
    );
  }
  const text = typeof value === "string" ? value : String(value); // null, a number, a boolean: as stored
  return <>{text}{typeof value === "string" && ISO.test(value) && !Number.isNaN(Date.parse(value)) ? <span className="subtle"> ({formatMoment(value, { lang, day: "always" })})</span> : null}</>;
}

function useNow(on: boolean) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!on) return;
    setNow(Date.now());
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [on]);
  return now;
}

type Note = "approved" | "declined" | "ended" | "loginEnded" | "expired";

export function OwnerApproval() {
  const { isOwner } = useSession();
  const pending = usePendingOwnerRequests(isOwner);
  const [note, setNote] = useState<Note | null>(null);
  const requests = pending.data ?? [];
  const now = useNow(requests.length > 0 || note !== null);
  const live = requests.filter((r) => Date.parse(r.expiresAt) > now).sort((a, b) => (a.createdAt < b.createdAt ? -1 : 1));
  const shown = live[0] ?? null;
  const expiredHere = requests.length > live.length;
  useEffect(() => { if (expiredHere) setNote("expired"); }, [expiredHere]);
  useEffect(() => {
    if (note === null) return;
    const id = setTimeout(() => setNote(null), 10_000);
    return () => clearTimeout(id);
  }, [note]);
  const { t } = useT();
  if (!isOwner || (shown === null && note === null)) return null;
  return (
    <div className="owner-approval" data-testid="owner-approval">
      {note ? <p className="hint" role="status" data-testid="owner-note" data-kind={note}>{t(`owner.note.${note}`)}</p> : null}
      {shown ? <OwnerDialog key={shown.id} request={shown} more={live.length - 1} onNote={setNote} /> : null}
    </div>
  );
}

function OwnerDialog({ request, more, onNote }: { request: OwnerRequestOut; more: number; onNote: (kind: Note) => void }) {
  const { t } = useT();
  const { toastError } = useToast();
  const decide = useDecideOwnerRequest();
  const titleId = useId();
  const busy = decide.isPending;
  /* The dialog itself takes the focus, never a button: a key typed meanwhile cannot decide anything. Escape does nothing: it leaves only by Approve, Decline, the expiry or the server ending it. */
  const dialog = useCardDialog({ onClose: () => undefined, dismiss: false, initialFocus: "dialog" });
  function act(decision: "approve" | "decline") {
    if (busy) return;
    decide.mutate({ id: request.id, decision }, {
      onSuccess: () => onNote(decision === "approve" ? "approved" : "declined"),
      onError: (e) => {
        const code = e instanceof ApiError ? e.code : "";
        if (code === "request_ended") onNote("ended");
        else if (code === "login_ended") onNote("loginEnded");
        else toastError(e);
      },
    });
  }
  return (
    <dialog {...dialog} tabIndex={-1} className="card-dialog owner-dialog" aria-labelledby={titleId} data-testid="owner-card" data-request={request.id}>
      <Card variant="notice" data-state="request" className="request-card request-card-owner">
        <Card.Header title={t("owner.title")} titleId={titleId} />
        <Card.Body>
          <p className="hint">{t("owner.text")}</p>
          <div className="owner-card-stored" role="group" aria-label={t("owner.card.stored")} data-testid="owner-card-stored"><Stored value={request.card} /></div>
          <p className="hint">{t("owner.card.after.hint")}</p>
          <div className="notice-actions">
            <Button size="sm" disabled={busy} onClick={() => act("decline")}>{t("owner.decline")}</Button>
            <Button size="sm" variant="primary" disabled={busy} onClick={() => act("approve")}>{t("owner.approve")}</Button>
          </div>
          {more > 0 ? <p className="hint" data-testid="owner-more">{t("owner.more", { n: more })}</p> : null}
        </Card.Body>
      </Card>
    </dialog>
  );
}
