/* CL-969: an admin erases the text of a message, or the title of a thread, for good. The server says who may (`canErase`); the words that are the same as at a comment are the app's own (`ticket.erase`). */
import { ApiError, Ask, Button, type Erased, formatDay, Menu, useState, useT, useToast } from "@crewhub/plugin-sdk/pages";
import { useErase } from "./api";

/** The "…" menu of a message or of a title, for who may erase it: not a button in the open for something that cannot be undone. `number`: of the message; null: the title. `of`: whose message, or which title. */
export function EraseMenu({ id, number, of }: Readonly<{ id: string; number: number | null; of: string }>) {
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
      <Menu trigger="more" className="thread-more" name={t("nav.projectActions", { name: of })} align={number === null ? "start" : "end"} items={[{ label: button, danger: true, onSelect: () => setOpen(true) }]} />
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
