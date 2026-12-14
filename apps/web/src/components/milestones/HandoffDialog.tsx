/* The hand-off dialog (CL-37 M7): what a hand-off would take now and what it would leave alone and why, to whom, and the
   confirmation. A `card-dialog` (a native modal <dialog> around a Card). The preview is the server's; each ticket it would
   take has a box (Field `control="checkbox"`), ticked at first: the person unticks the ones to keep, and they are listed as
   "Left held by you". The dialog sends back the `{id, version}` of the ticked ones, in the preview's order, to the recipient
   it shows. What was unticked stays unticked when the preview is reloaded. When something changed meanwhile (409
   `snapshot_stale` or `version_conflict`) the preview is reloaded and the person looks again. A hand-off that did not get
   through (no answer, a 5xx) may have happened all the same: the dialog keeps what it sent and "Try again" sends exactly
   that once more with the same `requestId`, so nothing is handed off twice. The caller mounts a
   fresh dialog for every opening (a `key`), so each one starts with the default recipient and no message. */
import { useRef, useState } from "react";
import { ApiError } from "../../api/client";
import { useAgents } from "../../api/agents";
import { isLiveLead, type AgentOut, type ExcludedTicket, type HandoffExclusion, type HandoffOut, type HandoffPreviewResponse, type HandoffRequest, type Milestone, type TicketSummary } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { MiniIcon } from "../board/icons";
import { Button, Card, Chip, Field, useCardDialog } from "../primitives";
import { ConfirmRow, useConfirm } from "../settings/confirm";
import { useAllMilestoneTickets, useHandoff, useHandoffPreview } from "../../api/milestones";

/* Why a ticket stays, spelled out: a key built from a value is not checked against the table. */
const REASON: Record<HandoffExclusion, string> = {
  planned: "handoff.reason.planned",
  in_progress: "handoff.reason.in_progress",
  review: "handoff.reason.review",
  done: "handoff.reason.done",
  assigned_other: "handoff.reason.assigned_other",
  waiting: "handoff.reason.waiting",
  archived: "handoff.reason.archived",
  carrier: "handoff.reason.carrier",
  cap: "handoff.reason.cap",
};

/** Who can receive a hand-off: the enabled lead agents, by name. */
export const recipientsOf = (agents: readonly AgentOut[]): AgentOut[] =>
  agents.filter((a) => isLiveLead(a)).sort((a, b) => a.displayName.localeCompare(b.displayName));

/** What the hand-off sends, without its `requestId`. */
type HandoffBody = Omit<HandoffRequest, "requestId">;

/** The id of a request: the same content keeps it (a retry), other content gets a new one. */
export function requestIdFor(last: { content: string; id: string } | null, body: HandoffBody): { content: string; id: string } {
  const content = JSON.stringify([body.revision, body.recipientId ?? null, body.tickets.map((k) => [k.id, k.version])]);
  return last?.content === content ? last : { content, id: crypto.randomUUID() };
}

/** What goes of a preview: the tickets that were not unticked, in the preview's order. */
export const pickedOf = <T extends { id: string }>(included: readonly T[], left: ReadonlySet<string>): T[] => included.filter((k) => !left.has(k.id));

/** A group of tickets. With `pick` each row has a box, named by the ticket's key and described by its title. */
function Rows({
  title,
  testid,
  rows,
  hint,
  pick,
}: {
  title: string;
  testid: string;
  rows: { id: string; key: string; title: string | undefined; held?: boolean; reason?: ExcludedTicket["reason"] }[];
  hint?: string;
  pick?: { left: ReadonlySet<string>; toggle: (id: string) => void; disabled: boolean };
}) {
  const { t } = useT();
  const headingId = `${testid}-title`;
  return (
    <section aria-labelledby={headingId} data-testid={testid}>
      <h3 className="eyebrow" id={headingId}>
        {title}
      </h3>
      {hint ? (
        <p className="hint">
          {hint}
        </p>
      ) : null}
      <ul className="handoff-list">
        {rows.map((k) => (
          <li key={k.id} className="handoff-item" data-ticket={k.key}>
            {pick ? (
              <Field
                control="checkbox"
                label={<span className="row-id">{k.key}</span>}
                checked={!pick.left.has(k.id)}
                disabled={pick.disabled}
                aria-describedby={`${testid}-${k.id}`}
                onChange={() => pick.toggle(k.id)}
              />
            ) : (
              <span className="row-id">{k.key}</span>
            )}
            <span className="row-title" id={`${testid}-${k.id}`}>
              {k.title ?? ""}
            </span>
            {k.reason ? (
              <span className="handoff-reason">{t(REASON[k.reason])}</span>
            ) : k.held ? (
              <Chip tone="prepared" icon={<MiniIcon name="box" size="sm" />}>
                {t("handoff.prepared")}
              </Chip>
            ) : (
              <span />
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function HandoffDialog({ milestone: m, slug, open, onClose, onDone }: { milestone: Milestone; slug: string; open: boolean; onClose: () => void; onDone: (handoff: HandoffOut) => void }) {
  const { t } = useT();
  const closeButton = useRef<HTMLButtonElement>(null);
  const lastRequest = useRef<{ content: string; id: string } | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  /* The tickets the person unticked, by id: they stay with them, whatever preview comes next. */
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  /* What was sent and got no answer, with the preview it came from: shown as it was until it got through or was refused. */
  const [unanswered, setUnanswered] = useState<{ body: HandoffBody; preview: HandoffPreviewResponse } | null>(null);
  const confirm = useConfirm();
  const agents = useAgents(open);
  const preview = useHandoffPreview(m.id, chosen, open);
  const tickets = useAllMilestoneTickets(m.id, open);
  const handoff = useHandoff(slug, m.id);
  const dialog = useCardDialog({ open, onClose, backdrop: true, initialFocus: closeButton });

  const recipients = recipientsOf(agents.data?.agents ?? []);
  const data = unanswered?.preview ?? preview.data;
  const noRecipient = preview.error instanceof ApiError && preview.error.code === "no_handoff_recipient";
  const recipientId = chosen ?? data?.recipient.id ?? "";
  const recipientName = data?.recipient.displayName ?? recipients.find((a) => a.id === recipientId)?.displayName ?? recipientId;
  const known = new Map<string, TicketSummary>((tickets.data ?? []).map((k) => [k.id, k]));
  const included = data?.included ?? [];
  const excluded = data?.excluded ?? [];
  const picked = pickedOf(included, left);
  const kept = included.filter((k) => left.has(k.id));
  const n = picked.length;
  const one = n === 1;
  const busy = handoff.isPending;
  const toggle = (id: string) =>
    setLeft((was) => {
      const next = new Set(was);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  const send = () => {
    if (!data || n === 0) return;
    const body: HandoffBody = unanswered?.body ?? { revision: m.revision, recipientId: data.recipient.id, tickets: picked.map((k) => ({ id: k.id, version: k.version })) };
    lastRequest.current = requestIdFor(lastRequest.current, body);
    setNotice(null);
    handoff.mutate(
      { ...body, requestId: lastRequest.current.id },
      {
        onSuccess: (res) => {
          lastRequest.current = null;
          onDone(res.handoff);
        },
        onError: (e) => {
          if (!(e instanceof ApiError && e.status >= 400 && e.status < 500)) {
            /* no answer or a 5xx: it may have happened. The same content goes again with the same requestId. */
            setUnanswered({ body, preview: data });
            setNotice(t("handoff.failed"));
            return;
          }
          setUnanswered(null);
          lastRequest.current = null;
          if (e.code === "snapshot_stale" || e.code === "version_conflict" || e.code === "request_conflict") {
            /* the page and the preview (under the milestone's key) are refreshed by the mutation's `onSettled`; the person looks again */
            setNotice(t("handoff.stale"));
          } else {
            const key = `error.${e.code}`;
            const known = t(key);
            setNotice(known !== key ? known : e.message);
            if (e.code === "no_handoff_recipient") void agents.refetch();
          }
        },
      },
    );
  };

  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby="handoff-title" data-testid="handoff-dialog">
      {open ? (
        <Card>
          <Card.Header
            title={t("handoff.title", { key: m.key })}
            titleId="handoff-title"
            action={<Button ref={closeButton} variant="ghost" size="sm" iconOnly icon={<Icon name="x" />} aria-label={t("handoff.close")} onClick={onClose} />}
          />
          <Card.Body>
            <div className="stack">
              <p className="muted text-sm">
                {t("handoff.intro")}
              </p>
              {agents.isSuccess && recipients.length === 0 ? (
                <p className="muted text-sm" role="alert" data-testid="handoff-no-recipient">
                  {t("handoff.recipient.none")}
                </p>
              ) : (
                <Field
                  control="select"
                  label={t("handoff.recipient")}
                  hint={t("handoff.recipient.hint")}
                  error={noRecipient ? t("error.no_handoff_recipient") : undefined}
                  value={recipients.some((a) => a.id === recipientId) ? recipientId : ""}
                  disabled={busy || confirm.open || unanswered !== null}
                  onChange={(e) => {
                    setNotice(null);
                    setChosen(e.target.value || null);
                  }}
                >
                  {recipients.some((a) => a.id === recipientId) ? null : <option value="">{t("handoff.recipient.choose")}</option>}
                  {recipients.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.displayName}
                    </option>
                  ))}
                </Field>
              )}
              {notice ? (
                <p className="milestone-error" role="alert" style={{ margin: 0 }} data-testid="handoff-notice">
                  {notice}
                </p>
              ) : null}
              {data ? (
                <>
                  {included.length > 0 ? (
                    <Rows
                      title={kept.length > 0 ? t("handoff.included.some", { n, all: included.length }) : t("handoff.included", { n })}
                      testid="handoff-included"
                      hint={t("handoff.choose")}
                      pick={{ left, toggle, disabled: busy || confirm.open || unanswered !== null }}
                      rows={included.map((k) => ({ id: k.id, key: k.key, title: known.get(k.id)?.title, held: known.get(k.id)?.held }))}
                    />
                  ) : (
                    <p className="muted text-sm" data-testid="handoff-nothing">
                      {t("handoff.nothing", { name: recipientName })}
                    </p>
                  )}
                  {kept.length > 0 ? (
                    <Rows title={t("handoff.kept", { n: kept.length })} testid="handoff-kept" rows={kept.map((k) => ({ id: k.id, key: k.key, title: known.get(k.id)?.title, held: known.get(k.id)?.held }))} />
                  ) : null}
                  {excluded.length > 0 ? (
                    <Rows title={t("handoff.excluded", { n: excluded.length })} testid="handoff-excluded" rows={excluded.map((k) => ({ id: k.id, key: k.key, title: known.get(k.id)?.title, reason: k.reason }))} />
                  ) : null}
                  {excluded.some((k) => k.reason === "cap") ? (
                    <p className="hint" data-testid="handoff-cap">
                      {t("handoff.cap", { cap: data.cap })}
                    </p>
                  ) : null}
                </>
              ) : preview.isError && !noRecipient ? (
                <div className="milestone-conflict" role="alert" data-testid="handoff-load-error">
                  <span>{t("handoff.loadError")}</span>
                  <Button size="sm" onClick={() => void preview.refetch()}>
                    {t("handoff.retry")}
                  </Button>
                </div>
              ) : preview.isPending && !noRecipient && recipients.length > 0 ? (
                <p className="muted text-sm">
                  {t("handoff.loading")}
                </p>
              ) : null}
            </div>
          </Card.Body>
          <Card.Footer>
            <div className="cluster">
              {unanswered ? (
                <>
                  <Button variant="accent" disabled={busy} onClick={send} data-testid="handoff-again">
                    {t("handoff.retry")}
                  </Button>
                  <Button onClick={onClose}>{t("common.cancel")}</Button>
                </>
              ) : confirm.open ? (
                <ConfirmRow confirm={confirm} question={t(one ? "handoff.ask.one" : "handoff.ask", { n, name: recipientName })} disabled={busy} onConfirm={send} />
              ) : (
                <>
                  <Button variant="accent" ref={confirm.trigger} disabled={!data || n === 0 || busy || preview.isFetching} onClick={confirm.ask} data-testid="handoff-submit">
                    {t(one ? "handoff.submit.one" : "handoff.submit", { n })}
                  </Button>
                  <Button onClick={onClose}>{t("common.cancel")}</Button>
                </>
              )}
            </div>
          </Card.Footer>
        </Card>
      ) : null}
    </dialog>
  );
}
