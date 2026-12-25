/* CL-969: an admin erases the text of a message, or the title of a thread, for good. The server says who may (`canErase`); the words that are the same as at a comment are the app's own (`ticket.erase`). */
import { ApiError, Ask, Button, type Erased, formatDay, useState, useT, useToast } from "@crewhub/plugin-sdk/pages";
import { useErase } from "./api";

/** `number`: of the message; null: the title. */
export function EraseText({ id, number, author }: Readonly<{ id: string; number: number | null; author?: string }>) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const [open, setOpen] = useState(false);
  const erase = useErase(id, number);
  const button = t(number === null ? "erase.title.button" : "ticket.erase.text.button");
  const failed = (e: unknown) => {
    setOpen(false);
    if (!(e instanceof ApiError) || e.status === 0 || e.status >= 500) toast(t("ticket.erase.unsure")); // only an answer of the server says that nothing was erased
    else if (e.status === 409) toast(e.message);
    else toastError(e);
  };
  return (
    <>
      <Button size="sm" variant="ghost" aria-label={author ? `${button} · ${author}` : undefined} onClick={() => setOpen(true)}>{button}</Button>
      {open ? (
        <Ask title={button} lines={[t(number === null ? "erase.title.ask" : "erase.message.ask"), `${t("ticket.erase.stays")} ${t("erase.copies")}`, t("ticket.erase.backup")]} busy={erase.isPending} onClose={() => setOpen(false)}>
          <Button variant="danger" disabled={erase.isPending} onClick={() => erase.mutate(undefined, { onSuccess: () => setOpen(false), onError: failed })}>{t("ticket.erase.go")}</Button>
        </Ask>
      ) : null}
    </>
  );
}

/** In the place of the text, or under "Title erased". */
export function ErasedLine({ erased, title = false }: Readonly<{ erased: Erased; title?: boolean }>) {
  const { t, lang } = useT();
  return <p className="hint thread-erased">{t(title ? "erased.title.by" : "erased.message", { name: erased.by, date: formatDay(erased.at, { lang }) })}</p>;
}
