/* Blockers and links of a ticket (CL-113 PR 1, design "All" on the ticket-page designs page). Nothing is drawn for what a ticket
   does not have: no heading, no count, no "none yet" line, no open input. What it has shows as chips in one wrapping row (Blocked
   by and Blocking: a Chip.Link of type `ticket`; links: the link chips), followed by one ghost Add Button whose Menu offers a blocker,
   a blocked ticket or a link. A choice opens one Field (the ticket picker, or the link input) under the row; it stays for the next
   one until Cancel or Escape closes it.
   Only primitives and their variants. */
import { useEffect, useRef, useState, type ClipboardEvent, type FormEvent, type KeyboardEvent } from "react";
import type { LinkOut, RelationRef } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { useToast } from "../Toast";
import { Button, Chip, Field, Menu, type MenuItem } from "../primitives";
import { useAddBlocker, useAddBlocking, useAddLinks, useLinkTypes, useRemoveBlocker, useRemoveLink } from "../../api/tickets";
import { TicketLinkChip } from "./LinkChip";
import { TicketPicker } from "./TicketPicker";

type Adding = "blocker" | "blocking" | "link";
type Translate = (key: string, vars?: Record<string, string | number>) => string;

function RelationChip({ r, direction, t }: { r: RelationRef; direction: "by" | "blocking"; t: Translate }) {
  const state = r.rejected ? t("ticket.relations.rejected") : !r.active ? t("ticket.relations.released") : direction === "blocking" ? t("ticket.relations.blockedByThis") : t("ticket.relations.until");
  return (
    <Chip.Link
      type="ticket"
      to={`/t/${r.key}`}
      icon={<Icon name={direction === "by" ? "clock" : "arrow-right"} size="sm" />}
      linkKey={r.key}
      title={r.title}
      state={state}
      hint={direction === "by" ? (r.rejected && r.active ? t("ticket.relations.rejectedHint", { key: r.key }) : r.active ? t("ticket.relations.chipHint", { key: r.key }) : undefined) : (r.active ? t("ticket.relations.blockingHint", { key: r.key }) : undefined)}
    />
  );
}

export function Connections({
  ticketRef, ticketId, ticketKey, blockedBy, blocking, links,
}: { ticketRef: string; ticketId: string; ticketKey: string; blockedBy: RelationRef[]; blocking: RelationRef[]; links: LinkOut[] }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const types = useLinkTypes();
  const addBlocker = useAddBlocker(ticketRef);
  const addBlocking = useAddBlocking(ticketRef, ticketKey);
  const removeBlocker = useRemoveBlocker(ticketRef);
  const addLinks = useAddLinks(ticketRef);
  const removeLink = useRemoveLink(ticketRef);
  const [adding, setAdding] = useState<Adding | null>(null);
  const [text, setText] = useState("");
  const form = useRef<HTMLFormElement>(null);
  const row = useRef<HTMLDivElement>(null);
  /* A Field or a chip that goes away takes the focus with it: it returns to the Add trigger (the only menu button in the row). */
  const focusAdd = () => window.setTimeout(() => row.current?.querySelector<HTMLElement>('button[aria-haspopup="menu"]')?.focus(), 0);
  const close = () => {
    setAdding(null);
    focusAdd();
  };

  /* Never offered: the ticket itself and the tickets it already has a relation with, in either direction. */
  const related = [ticketId, ...[...blockedBy, ...blocking].flatMap((r) => [r.id, r.key])];
  const projectKey = ticketKey.slice(0, ticketKey.lastIndexOf("-"));

  /* The Menu hands the focus back to its trigger when it closes: the Field takes it after that. */
  useEffect(() => {
    if (!adding) return;
    const timer = window.setTimeout(() => form.current?.querySelector<HTMLElement>("input")?.focus(), 0);
    return () => window.clearTimeout(timer);
  }, [adding]);

  const open = (kind: Adding) => () => {
    setText("");
    setAdding(kind);
  };
  const items: MenuItem[] = [
    { label: t("ticket.connections.blockedBy"), icon: <Icon name="clock" size="sm" />, onSelect: open("blocker") },
    { label: t("ticket.connections.blocks"), icon: <Icon name="arrow-right" size="sm" />, onSelect: open("blocking") },
    { label: t("ticket.connections.link"), icon: <Icon name="link" size="sm" />, onSelect: open("link") },
  ];

  function submitLink(value: string) {
    const v = value.trim();
    if (!v || addLinks.isPending) return;
    addLinks.mutate(v, {
      onSuccess: (count) => {
        if (count === 0) toast(t("ticket.links.none"));
        else {
          setText("");
          toast(count === 1 ? t("ticket.links.added.one") : t("ticket.links.added.other", { count }));
        }
      },
      onError: toastError,
    });
  }
  const onLinkSubmit = (e: FormEvent) => {
    e.preventDefault();
    submitLink(text);
  };
  const onPaste = (e: ClipboardEvent<HTMLInputElement>) => {
    const pasted = e.clipboardData.getData("text");
    if (!pasted.trim()) return;
    e.preventDefault();
    setText(pasted);
    submitLink(pasted);
  };
  const onKeyDown = (e: KeyboardEvent<HTMLFormElement>) => {
    /* The picker's own list takes the first Escape (it closes itself and stops it); the next one closes the Field. */
    if (e.key === "Escape" && !e.defaultPrevented) close();
  };

  return (
    <section className="connections" aria-label={t("ticket.connections.label")} data-testid="relations">
      <div className="cluster connections-row" ref={row}>
        {blockedBy.length > 0 ? (
          <ul className="link-list" data-testid="blocked-by-list" aria-label={t("ticket.connections.blockedByList")}>
            {blockedBy.map((r) => (
              <li key={r.id} className="link-item" data-active={r.active ? "" : undefined}>
                <RelationChip r={r} direction="by" t={t} />
                <Button
                  variant="ghost"
                  size="sm"
                  iconOnly
                  icon={<Icon name="x" size="sm" />}
                  aria-label={t("ticket.relations.remove", { key: r.key })}
                  aria-disabled={removeBlocker.isPending || undefined}
                  onClick={() => !removeBlocker.isPending && removeBlocker.mutate(r.key, { onSuccess: focusAdd, onError: toastError })}
                />
              </li>
            ))}
          </ul>
        ) : null}
        {blocking.length > 0 ? (
          <ul className="link-list" data-testid="blocking-list" aria-label={t("ticket.connections.blockingList")}>
            {blocking.map((r) => (
              <li key={r.id} className="link-item">
                <RelationChip r={r} direction="blocking" t={t} />
              </li>
            ))}
          </ul>
        ) : null}
        {links.length > 0 ? (
          <ul className="link-list" data-testid="link-list" aria-label={t("ticket.connections.linkList")}>
            {links.map((l) => (
              <li key={l.id} className="link-item">
                <TicketLinkChip link={l} types={types.data?.types} />
                <Button
                  variant="ghost"
                  size="sm"
                  iconOnly
                  icon={<Icon name="x" size="sm" />}
                  aria-label={t("ticket.links.remove", { ref: l.ref })}
                  aria-disabled={removeLink.isPending || undefined}
                  onClick={() => !removeLink.isPending && removeLink.mutate(l.id, { onSuccess: focusAdd, onError: toastError })}
                />
              </li>
            ))}
          </ul>
        ) : null}
        <Menu
          trigger={{ label: t("ticket.connections.add"), icon: <Icon name="plus" size="sm" />, variant: "ghost", size: "sm", ariaLabel: t("ticket.connections.addAria") }}
          items={items}
          name={t("ticket.connections.addMenu")}
        />
      </div>

      {adding ? (
        <form ref={form} className="link-add" onSubmit={adding === "link" ? onLinkSubmit : (e) => e.preventDefault()} onKeyDown={onKeyDown} data-testid="connections-form">
          {adding === "link" ? (
            <>
              <Field
                inline
                hideLabel
                className="grow"
                size="sm"
                label={t("ticket.links.add")}
                id="link-input"
                value={text}
                placeholder={t("ticket.links.placeholder")}
                hint={t("ticket.links.hint")}
                onChange={(e) => setText(e.target.value)}
                onPaste={onPaste}
              />
              <Button size="sm" type="submit" disabled={addLinks.isPending || !text.trim()}>{t("ticket.links.addButton")}</Button>
            </>
          ) : (
            <TicketPicker
              key={adding}
              hideLabel
              className="grow"
              size="sm"
              id={adding === "blocker" ? "blocker-search" : "blocking-search"}
              label={adding === "blocker" ? t("ticket.relations.add") : t("ticket.relations.addBlocking")}
              placeholder={adding === "blocker" ? t("ticket.relations.addPlaceholder") : t("ticket.relations.addBlockingPlaceholder")}
              name={t("ticket.relations.matches")}
              projectKey={projectKey}
              exclude={related}
              onPick={(m) => {
                const mutation = adding === "blocker" ? addBlocker : addBlocking;
                const done = adding === "blocker" ? t("ticket.relations.added", { key: m.key }) : t("ticket.relations.addedBlocking", { key: m.key });
                mutation.mutate(m.key, { onSuccess: () => toast(done), onError: toastError });
              }}
            />
          )}
          <Button size="sm" variant="ghost" type="button" onClick={close}>{t("ticket.connections.cancel")}</Button>
        </form>
      ) : null}
    </section>
  );
}
