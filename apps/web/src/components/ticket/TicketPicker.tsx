/* The ticket picker (CL-44 T68): the one way to choose a ticket by typing. A Menu in its combobox variant (a Field with a list
   under it): type a key (`CL-12`), a bare number (`12`, a ticket of `projectKey`) or words of a title, and the tickets that
   match are listed with key, title and status; arrows and Enter, or a click, choose one. Used by "Blocked by / Blocking" on
   the ticket page and by "Attach existing…" on a milestone. */
import { useTicketMatches } from "../../api/tickets";
import { useEffect, useState } from "react";
import type { TicketSummary } from "../../api/types";
import { useT } from "../../i18n";
import { Chip, Menu } from "../primitives";
import { parseTicketQuery, rankTickets } from "./ticket-query";

export type PickedTicket = Pick<TicketSummary, "id" | "key" | "title" | "status" | "resolution" | "version">;

/** Where the picker looks: one project, and with `milestone: "none"` only its tickets that are in no milestone. */
export interface TicketScope {
  project: string;
  milestone?: "none";
}

export interface TicketPickerProps {
  label: string;
  hideLabel?: boolean;
  placeholder?: string;
  size?: "md" | "sm";
  id?: string;
  className?: string;
  /** Accessible name of the list of matches. */
  name: string;
  /** The key of the project the picker stands in: a bare number is a ticket of that project. */
  projectKey: string;
  /** Without a scope the picker searches every project, and lists nothing until there is a text. With one it lists the
      scope's tickets, newest update first, also without a text. */
  scope?: TicketScope;
  /** Ticket ids or keys that are never listed: the ticket itself, the tickets already related. */
  exclude?: readonly string[];
  /** Choose several: the ids that are chosen. The list stays open and the text stays. */
  picked?: readonly string[];
  /** Rows shown at most. */
  limit?: number;
  onPick: (ticket: PickedTicket) => void;
}

const DEBOUNCE_MS = 200;

export function useDebounced<T>(value: T, ms: number): T {
  const [late, setLate] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setLate(value), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return late;
}

export function TicketPicker({ label, hideLabel, placeholder, size, id, className, name, projectKey, scope, exclude, picked, limit = 8, onPick }: TicketPickerProps) {
  const { t } = useT();
  const [text, setText] = useState("");
  const asked = useDebounced(text, DEBOUNCE_MS);
  const query = parseTicketQuery(asked, projectKey);
  const found = useTicketMatches(query, scope, exclude?.length ?? 0);
  const listing = query !== null || scope !== undefined;
  /* The rows are the answer to another text (the typing is ahead of the question, or the question is out): they show, to
     keep the list still, but the Menu lets nobody choose one. A refresh of the same question is not that. */
  const busy = text.trim() !== asked.trim() || (listing && (found.isPending || found.isPlaceholderData));
  const rows = listing ? rankTickets(found.data ?? [], query, exclude).slice(0, limit) : [];
  const multiple = picked !== undefined;

  let status: string | undefined;
  if (rows.length) status = t(rows.length === 1 ? "ticket.picker.count.one" : "ticket.picker.count", { n: rows.length });
  else if (busy) status = text.trim() || scope ? t("ticket.picker.searching") : undefined;
  else if (listing) status = t(found.isError ? "ticket.picker.error" : "ticket.picker.noMatch");

  return (
    <Menu
      trigger="combobox"
      className={className}
      field={{ label, hideLabel, placeholder, size, id, maxLength: 200 }}
      name={name}
      text={text}
      onText={setText}
      busy={busy}
      status={status}
      multiple={multiple}
      items={rows.map((r) => ({
        value: r.id,
        label: r.key,
        hint: r.title,
        trail: <Chip.Status value={r.status} resolution={r.resolution} />,
        checked: multiple ? picked.includes(r.id) : undefined,
        onSelect: () => {
          if (!multiple) setText("");
          onPick(r);
        },
      }))}
    />
  );
}
