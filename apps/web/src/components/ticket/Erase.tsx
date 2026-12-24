/* CL-967: an admin erases the kept text of a comment for good: of a deleted comment, of a comment that was edited (what it said before), and of one question of a card with its answer. The server
   says per comment and per question what this person may erase now (`canErase`); this page only asks the question and says who erased it. */
import { useState } from "react";
import type { QueryKey } from "@tanstack/react-query";
import { api, ApiError } from "../../api/client";
import type { Erased } from "../../api/types";
import { useT } from "../../i18n";
import { formatDay } from "../../lib/time";
import { Button } from "../primitives";
import { useToast } from "../Toast";
import { Ask, useWrite } from "./Removal";

export type EraseKind = "text" | "older" | "report" | "card";

/** `editedAt`: of the comment, or of the answer on the card, as this page read it: the server erases nothing when it changed since. */
export function EraseText({ kind, author, path, editedAt, refresh }: { kind: EraseKind; author?: string; path: string; editedAt: string | null; refresh: QueryKey[] }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const [open, setOpen] = useState(false);
  const what = kind === "text" || kind === "older" ? { what: kind } : {}; // a comment of a ticket has both
  const write = useWrite(() => api.post<void>(`${path}/erase`, { editedAt, ...what }), refresh);
  const button = t(`ticket.erase.${kind === "report" ? "text" : kind}.button`);
  const failed = (e: unknown) => {
    setOpen(false);
    if (!(e instanceof ApiError) || e.status === 0 || e.status >= 500) toast(t("ticket.erase.unsure")); // only an answer of the server says that nothing was erased
    else if (e.status === 409 && e.code === "conflict") toast(e.message);
    else toastError(e);
  };
  const stays = [t("ticket.erase.stays"), kind === "text" || kind === "report" ? t("ticket.erase.files") : "", t("ticket.erase.copies")].filter(Boolean).join(" ");
  return (
    <>
      <Button size={kind === "card" ? "sm" : undefined} variant="ghost" aria-label={author ? `${button} · ${author}` : undefined} onClick={() => setOpen(true)}>{button}</Button>
      {open ? (
        <Ask title={button} lines={[t(`ticket.erase.${kind}.ask`), stays, t("ticket.erase.backup")]} busy={write.isPending} onClose={() => setOpen(false)}>
          <Button variant="danger" disabled={write.isPending} onClick={() => write.mutate(undefined, { onSuccess: () => setOpen(false), onError: failed })}>{t("ticket.erase.go")}</Button>
        </Ask>
      ) : null}
    </>
  );
}

/** In the place of the text. */
export function ErasedLine({ erased, card = false }: { erased: Erased; card?: boolean }) {
  const { t, lang } = useT();
  const v = { name: erased.by, date: formatDay(erased.at, { lang }) };
  const text = t(card ? "ticket.erase.card.done" : "ticket.erase.done", v);
  return <p className="muted">{erased.answers ? `${text} ${t("ticket.erase.answersOnCard")}` : text}</p>;
}
