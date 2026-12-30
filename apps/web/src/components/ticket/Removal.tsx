/* Removing a file and deleting a comment (CL-966): the two questions, for a ticket and for a report. The server says per file and per comment whether this person may
   (`canRemove`, `canDelete`), and which other texts show a file (`usedIn`); the words here say what goes and what stays. A composition of the `card-dialog` and Buttons. */
import { useId, useState, type ReactNode } from "react";
import { useMutation, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { deleteAttachment } from "../../api/attachments";
import { api } from "../../api/client";
import type { AttachmentOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Button, Card, useCardDialog } from "../primitives";
import { useToast } from "../Toast";
import { fmtSize } from "./format";

type T = ReturnType<typeof useT>["t"];
export type Home = "ticket" | "report";

/** "the description and a comment by Ann": every other text that shows the file, each once. */
export function placesOf(t: T, usedIn: AttachmentOut["usedIn"], home: Home): string {
  const words = [...new Set(usedIn.map((u) => (u.kind === "description" ? t(home === "report" ? "ticket.removal.inReport" : "ticket.removal.inDescription") : t("ticket.removal.inComment", { name: u.author ?? "" }))))];
  return words.length > 1 ? t("ticket.removal.and", { first: words.slice(0, -1).join(", "), last: words[words.length - 1] }) : (words[0] ?? "");
}

const sized = (f: AttachmentOut) => `${f.filename} (${fmtSize(f.size)})`;

/** A report has no history, so there its sentence is left out. */
export function fileQuestion(t: T, f: AttachmentOut, home: Home): string {
  const v = { name: f.filename, size: fmtSize(f.size) };
  return [
    f.usedIn.length > 0 ? t("ticket.removal.file.askUsed", { ...v, place: placesOf(t, f.usedIn, home) }) : t("ticket.removal.file.ask", v),
    home === "ticket" ? t("ticket.removal.file.history") : "",
    t("ticket.removal.file.backup"),
  ].filter(Boolean).join(" ");
}

/** What the question about a comment says, and which answers it has. `go`: the files that would go along; on a ticket a file that another text shows too stays, and so does everything when one of
 *  them may not be removed by this person (the server then refuses the whole). */
export function commentQuestion(t: T, files: AttachmentOut[], home: Home, admin: boolean): { lines: string[]; go: AttachmentOut[]; choice: boolean } {
  const used = files.filter((f) => f.usedIn.length > 0);
  const free = files.filter((f) => f.usedIn.length === 0);
  const refused = files.some((f) => !f.canRemove);
  const later = t(admin ? "ticket.erase.later.admin" : "ticket.erase.later"); // CL-967: the text can go for good after this
  const elsewhere = used.map((f) => t("ticket.removal.comment.usedElsewhere", { name: f.filename, place: placesOf(t, f.usedIn, home) }));
  const one = free.length === 1 ? ".one" : "";
  const v = { n: String(free.length), files: free.map(sized).join(", ") };
  if (home === "report") {
    // All of them go, also one that another text of the report shows: with its comment gone nobody could open it there
    const all = { n: String(files.length), files: files.map(sized).join(", ") };
    return {
      lines: [
        `${t("ticket.removal.report.ask")} ${later}`, ...(files.length > 0 ? [t(`ticket.removal.report.files${files.length === 1 ? ".one" : ""}`, all)] : []),
        ...used.map((f) => t("ticket.removal.report.usedElsewhere", { name: f.filename, place: placesOf(t, f.usedIn, home) })),
        ...(files.length > 0 ? [t("ticket.removal.comment.backup")] : []),
      ],
      go: files, choice: false,
    };
  }
  if (free.length === 0) return { lines: [`${t("ticket.removal.comment.ask")} ${later}`, ...elsewhere], go: [], choice: false };
  const stay = t(`ticket.removal.comment.stay${one}`);
  const tail = [...elsewhere, `${t("ticket.removal.comment.history")} ${later}`, t("ticket.removal.comment.backup"), t("ticket.removal.final")];
  if (refused) return { lines: [t(`ticket.removal.comment.has${one}`, v), t(`ticket.removal.comment.stays${one}`), ...tail], go: [], choice: false };
  return { lines: [t(`ticket.removal.comment.askFiles${one}`, v), t(`ticket.removal.comment.go${one}`), stay, ...tail], go: free, choice: true };
}

export function Ask({ title, lines, busy, onClose, children }: { title: string; lines: string[]; busy: boolean; onClose: () => void; children: ReactNode }) {
  const { t } = useT();
  const id = useId();
  const dialog = useCardDialog({ onClose, dismiss: !busy, initialFocus: "dialog" });
  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby={id} aria-describedby={`${id}-text`}>
      <Card>
        <Card.Header title={title} titleId={id} />
        <Card.Body>
          <div className="stack">
            <div className="stack" id={`${id}-text`}>{lines.map((line, i) => <p key={i}>{line}</p>)}</div>
            <div className="notice-actions">
              {children}
              <Button disabled={busy} onClick={onClose}>{t("common.cancel")}</Button>
            </div>
          </div>
        </Card.Body>
      </Card>
    </dialog>
  );
}

/* Whatever the answer is, the page reads again: a refusal can mean that somebody else was first. */
export function useWrite<V>(write: (v: V) => Promise<void>, refresh: QueryKey[]) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: write, onSettled: () => { for (const queryKey of refresh) void qc.invalidateQueries({ queryKey }); } });
}

export function RemoveFile({ file, home, refresh }: { file: AttachmentOut; home: Home; refresh: QueryKey[] }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const [open, setOpen] = useState(false);
  const write = useWrite(deleteAttachment, refresh);
  const remove = () => write.mutate(file.id, { onSuccess: () => { setOpen(false); toast(t("ticket.removal.file.done", { name: file.filename })); }, onError: (e) => { setOpen(false); toastError(e); } });
  return (
    <>
      <Button size="sm" variant="ghost" aria-label={t("ticket.removal.file.named", { name: file.filename })} onClick={() => setOpen(true)}>{t("ticket.removal.file.button")}</Button>
      {open ? (
        <Ask title={t("ticket.removal.file.button")} lines={[fileQuestion(t, file, home)]} busy={write.isPending} onClose={() => setOpen(false)}>
          <Button variant="danger" disabled={write.isPending} onClick={remove}>{t("ticket.removal.file.button")}</Button>
        </Ask>
      ) : null}
    </>
  );
}

/** `path` is the comment's own address; a ticket's comment takes the choice about its files along, a report's files always go. */
export function DeleteComment({ files, author, path, home, refresh }: { files: AttachmentOut[]; author: string; path: string; home: Home; refresh: QueryKey[] }) {
  const { t } = useT();
  const { toastError } = useToast();
  const [open, setOpen] = useState(false);
  const write = useWrite((choice: "" | "?files=remove" | "?files=keep") => api.del<void>(`${path}${choice}`), refresh);
  const { principal } = useSession();
  const { lines, go, choice } = commentQuestion(t, files, home, principal?.role === "admin");
  const send = (v: "" | "?files=remove" | "?files=keep") => write.mutate(v, { onSuccess: () => setOpen(false), onError: (e) => { setOpen(false); toastError(e); } });
  const one = go.length === 1 ? ".one" : "";
  return (
    <>
      <Button variant="ghost" aria-label={`${t("ticket.removal.comment.button")} · ${author}`} onClick={() => setOpen(true)}>{t("ticket.removal.comment.button")}</Button>
      {open ? (
        <Ask title={t("ticket.removal.comment.button")} lines={lines} busy={write.isPending} onClose={() => setOpen(false)}>
          {choice ? (
            <>
              <Button variant="danger" disabled={write.isPending} onClick={() => send("?files=remove")}>{t(`ticket.removal.comment.withFiles${one}`)}</Button>
              <Button variant="danger" disabled={write.isPending} onClick={() => send("?files=keep")}>{t(`ticket.removal.comment.keepFiles${one}`)}</Button>
            </>
          ) : (
            <Button variant="danger" disabled={write.isPending} onClick={() => send(home === "ticket" && files.length > 0 ? "?files=keep" : "")}>{t("ticket.removal.comment.button")}</Button>
          )}
        </Ask>
      ) : null}
    </>
  );
}
