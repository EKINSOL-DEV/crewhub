/* The tickets of a milestone (CL-37), grouped by status: "New ticket here" (a held ticket), "Attach existing…", and per row a
   Menu with Detach (a reason is required) and Release (prepared tickets only). Closed and archived milestones take no changes. */
import { Fragment, useState } from "react";
import { Link } from "react-router-dom";
import { ApiError } from "../../api/client";
import type { Milestone, TicketSummary } from "../../api/types";
import { useT } from "../../i18n";
import { MiniIcon } from "../board/icons";
import { Button, Card, Chip, Field, Menu, type MenuItem } from "../primitives";
import { useToast } from "../Toast";
import { AttachMenu } from "./AttachMenu";
import { groupByStatus, isOpen } from "./format";
import { useCreateHeldTicket, useDetachTickets, useMilestoneTickets, useReleaseTicket } from "../../api/milestones";

function NewHeldTicket({ milestone: m, slug }: { milestone: Milestone; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const create = useCreateHeldTicket(slug, m.id);
  const [title, setTitle] = useState("");
  const [error, setError] = useState<string | null>(null);
  return (
    <form
      className="milestone-new-ticket"
      data-testid="new-held-ticket"
      onSubmit={(e) => {
        e.preventDefault();
        const name = title.trim();
        if (!name) return setError(t("milestones.new.titleRequired"));
        setError(null);
        create.mutate(
          { title: name },
          {
            onSuccess: (data) => {
              setTitle("");
              toast(t("milestones.ticket.created", { key: data.ticket.key }));
            },
            onError: (err) => (err instanceof ApiError && err.code === "version_conflict" ? toast(t("milestones.conflict")) : toastError(err)),
          },
        );
      }}
    >
      <Field label={t("milestones.ticket.new")} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} placeholder={t("milestones.ticket.placeholder")} error={error ?? undefined} hint={error ? undefined : t("milestones.ticket.hint")} />
      <Field control="custom" spacer>
        <Button type="submit" disabled={create.isPending}>
          {t("milestones.ticket.create")}
        </Button>
      </Field>
    </form>
  );
}

function TicketRow({ ticket: k, items }: { ticket: TicketSummary; items: MenuItem[] }) {
  const { t } = useT();
  return (
    <li className="row-split" data-ticket={k.key} data-held={k.held ? "" : undefined} data-rejected={k.resolution === "rejected" ? "" : undefined}>
      <Link className="row" to={`/t/${k.key}`}>
        <Chip.Status value={k.status} iconOnly resolution={k.resolution} />
        <span className="row-id">{k.key}</span>
        <span className="row-title">{k.title}</span>
        {k.held ? (
          <Chip tone="prepared" icon={<MiniIcon name="box" size="sm" />}>
            {t("milestones.prepared")}
          </Chip>
        ) : (
          <span />
        )}
        <span className="row-hide-sm">
          {k.assignee ? (
            <Chip.Person person={k.assignee} />
          ) : null}
        </span>
      </Link>
      {items.length ? (
        <Menu
          trigger="more"
          name={t("milestones.ticket.actions", { key: k.key })}
          items={items}
        />
      ) : (
        <span />
      )}
    </li>
  );
}

export function TicketsCard({ milestone: m, slug }: { milestone: Milestone; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const list = useMilestoneTickets(m.id);
  const detach = useDetachTickets(slug, m.id);
  const release = useReleaseTicket(slug);
  const [detaching, setDetaching] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const rows = list.data?.pages.flatMap((p) => p.tickets) ?? [];
  const editable = isOpen(m.state) && m.archivedAt === null;
  const onError = (e: unknown) => (e instanceof ApiError && (e.code === "version_conflict" || e.code === "snapshot_stale") ? toast(t("milestones.ticket.stale")) : toastError(e));
  const itemsFor = (k: TicketSummary): MenuItem[] => {
    const items: MenuItem[] = [];
    if (k.held) items.push({ label: t("milestones.ticket.release"), onSelect: () => release.mutate({ ticket: k.key, version: k.version }, { onSuccess: () => toast(t("milestones.ticket.released", { key: k.key })), onError }) });
    if (editable) items.push({ label: t("milestones.ticket.detach"), onSelect: () => { setReason(""); setDetaching(k.id); } });
    return items;
  };
  const submitDetach = (k: TicketSummary) =>
    detach.mutate(
      { revision: m.revision, tickets: [{ id: k.id, version: k.version }], reason: reason.trim() },
      { onSuccess: () => { setDetaching(null); toast(t("milestones.ticket.detached", { key: k.key })); }, onError },
    );
  return (
    <Card aria-labelledby="tickets-title" data-testid="tickets-card">
      <Card.Header title={t("milestones.tickets.title")} titleId="tickets-title" />
      <Card.Body className="milestone-tickets-body">
        {editable ? (
          <div className="milestone-add">
            <NewHeldTicket milestone={m} slug={slug} />
            <AttachMenu milestone={m} slug={slug} />
          </div>
        ) : (
          <p className="muted" data-testid="tickets-locked">
            {m.archivedAt ? t("milestones.tickets.archived") : t("milestones.tickets.closed")}
          </p>
        )}
        {groupByStatus(rows).map((g) => (
          <section key={g.status} className="milestone-group" data-status={g.status} aria-label={t(`status.${g.status}`)}>
            <h3 className="eyebrow">
              <Chip.Status value={g.status} label={`${t(`status.${g.status}`)} · ${g.rows.length}`} />
            </h3>
            <ul className="list">
              {g.rows.map((k) => (
                <Fragment key={k.id}>
                  <TicketRow ticket={k} items={itemsFor(k)} />
                  {detaching === k.id ? (
                    <li className="milestone-detach">
                      <form
                        data-testid="detach-form"
                        onSubmit={(e) => {
                          e.preventDefault();
                          if (reason.trim()) submitDetach(k);
                        }}
                      >
                        <Field label={t("milestones.ticket.reason", { key: k.key })} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={200} autoFocus hint={t("milestones.ticket.reasonHint")} />
                        <Button type="submit" variant="danger" size="sm" disabled={!reason.trim() || detach.isPending}>
                          {t("milestones.ticket.detach")}
                        </Button>
                        <Button type="button" size="sm" onClick={() => setDetaching(null)}>
                          {t("common.cancel")}
                        </Button>
                      </form>
                    </li>
                  ) : null}
                </Fragment>
              ))}
            </ul>
          </section>
        ))}
        {list.isError ? (
          <Card.State role="alert">
            {t("milestones.tickets.loadError")}
          </Card.State>
        ) : null}
        {list.isSuccess && rows.length === 0 ? <Card.State>{t("milestones.tickets.empty")}</Card.State> : null}
        {list.hasNextPage ? (
          <div className="list-more">
            <Button size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
              {t("milestones.more")}
            </Button>
          </div>
        ) : null}
      </Card.Body>
    </Card>
  );
}
