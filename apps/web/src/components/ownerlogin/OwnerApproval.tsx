/* CL-246/269 C: the approval of the owner's terminal requests. A pending request takes PRECEDENCE over everything: it opens as the app's own modal dialog (`card-dialog`, a native <dialog>
   around a Card), so no drawer scrim, no Help dialog and no scrolling of the page can cover it, and it has no close button and no Escape: it leaves only by Approve, Decline, the request's
   expiry or the server saying it ended. Owner only: for anyone else nothing is asked and nothing is rendered.
   One request at a time, the OLDEST; the dialog is keyed by the request and the click carries that request's id, so "N more waiting" (text only) never lets Approve act on another one.
   WHAT IS SHOWN is the card's `lines`: the server writes them in the words of the card in the chat (`domain/request_cards.py`), and this page adds the moments of the login and of the request,
   in the reader's own time. Every value is a React text node: no HTML, no markdown, no link made of a value. A card without lines can only be declined. Approve works
   only after the whole card was in view, by the same part as the card in the chat (`useReadToEnd`). The Approve click is the owner's
   confirmation: no second click. */
import { useEffect, useId, useState } from "react";
import { ApiError } from "../../api/client";
import { useDecideOwnerRequest, usePendingOwnerRequests, type OwnerCard, type OwnerRequestOut } from "../../api/ownerLogin";
import type { PendingRequest } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { formatMoment } from "../../lib/time";
import { useToast } from "../Toast";
import { ReadFirst } from "../bubbles/ReadFirst";
import { Said } from "../bubbles/RequestCard";
import { useReadToEnd } from "../bubbles/useReadToEnd";
import { Button, Card, useCardDialog } from "../primitives";
import "./ownerlogin.css";

type Line = NonNullable<PendingRequest["facts"]>[number];
const text = (value: unknown) => (typeof value === "string" ? value : "");

function Lines({ card, lines, isOpen, onToggle }: { card: OwnerCard; lines: Line[]; isOpen: (name: string) => boolean; onToggle: (name: string) => void }) {
  const { t, lang } = useT();
  const terminal = (card.terminal ?? {}) as Record<string, unknown>;
  const moments = [["owner.card.signedIn", terminal.enrolledAt], ["owner.card.loginEnds", terminal.loginExpiresAt], ["owner.card.before", card.expiresAt]] as const;
  return (
    <dl className="owner-card-facts">
      {lines.map((line) => <div key={line.name} data-fact={line.name}><dt>{line.name}</dt><dd><Said fact={line} open={isOpen(line.name)} onToggle={() => onToggle(line.name)} /></dd></div>)}
      {moments.map(([key, at]) => <div key={key}><dt>{t(key)}</dt><dd>{formatMoment(text(at), { lang, day: "always" })}</dd></div>)}
    </dl>
  );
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
  const lines = Array.isArray(request.card.lines) ? (request.card.lines as Line[]) : [];
  const reading = useReadToEnd(request.id, JSON.stringify([request.id, lines]), lines, false);
  /* The dialog itself takes the focus, never a button: a key typed meanwhile cannot decide anything. Escape does nothing: it leaves only by Approve, Decline, the expiry or the server ending it. */
  const dialog = useCardDialog({ onClose: () => undefined, dismiss: false, initialFocus: "dialog" });
  /* Opening scrolls to the first control; the card starts at its title. */
  const { ref: box } = dialog;
  useEffect(() => { if (box.current) box.current.scrollTop = 0; }, [box]);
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
          <div className="notice-text owner-card-text" ref={reading.card} tabIndex={-1}>
            <p className="hint">{t(lines.length ? "owner.text" : "owner.card.noLines")}</p>
            {lines.length ? <div className="owner-card-lines" role="group" aria-label={t("owner.card.lines")} data-testid="owner-card-lines"><Lines card={request.card} lines={lines} isOpen={reading.isOpen} onToggle={reading.toggle} /></div> : null}
            {lines.length ? <p className="hint">{t("owner.card.after.hint")}</p> : null}
            <span ref={reading.end} aria-hidden="true" />
          </div>
          <div className="notice-actions" data-loose={reading.loose ? "" : undefined} ref={reading.actions}>
            <Button size="sm" disabled={busy} onClick={() => act("decline")}>{t("owner.decline")}</Button>
            <Button size="sm" variant="primary" disabled={busy || !reading.ready || lines.length === 0} onClick={() => { if (reading.begunHere()) act("approve"); }}>{t("owner.approve")}</Button>
            <ReadFirst reading={reading} shown={lines.length > 0} done="owner.readDone" />
          </div>
          {more > 0 ? <p className="hint" data-testid="owner-more">{t("owner.more", { n: more })}</p> : null}
        </Card.Body>
      </Card>
    </dialog>
  );
}
