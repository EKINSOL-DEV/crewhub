/* /p/:slug/threads/new (CL-969): a title and the first message. */
import { Button, Field, FieldError, FormActions, NO_ACTION, useNavigate, usePageLayout, useParams, useState, useT } from "@crewhub/plugin-sdk/pages";
import { useOpenThread, useThreads } from "./api";
import { Details, Frame, messageField, OutsideNote, useFailure, useMessage } from "./parts";

const TITLE_MAX = 100; // the server's own (`domain/threads.py`)

export default function NewThreadPage() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const navigate = useNavigate();
  const phone = usePageLayout();
  const list = useThreads(slug); // whether Threads is on, and whether an outside agent reads along
  const [title, setTitle] = useState("");
  const m = useMessage();
  const open = useOpenThread(slug);
  const failure = useFailure(open.error);
  const start = () => open.mutate({ title, ...m.body(title) }, { onSuccess: (r) => void navigate(`/p/${slug}/threads/${r.thread.id}`, { replace: true }) });
  const readOnly = open.isPending; // the page goes on to the new thread: a word typed now would be lost
  const buttons = (
    <>
      <Button to={`/p/${slug}/threads`}>{t("common.cancel")}</Button>
      <Button variant="primary" type="submit" disabled={m.empty || title.trim() === "" || open.isPending} data-testid="thread-start">{t("form.start")}</Button>
    </>
  );
  return (
    <Frame slug={slug} testId="page-thread-new" end={NO_ACTION} error={list.error}>
      {() => (
        <form className="thread-form" aria-label={t("new")} onSubmit={(e) => { e.preventDefault(); start(); }}>
          <h2 className="thread-title">{t("new")}</h2>
          <OutsideNote on={list.data?.pages[0]?.outside === true} />
          <Field label={t("form.title")} value={title} maxLength={TITLE_MAX} onChange={(e) => setTitle(e.target.value)} readOnly={readOnly} autoFocus data-testid="thread-title" />
          <Field control="textarea" rows={4} label={t("form.message")} hint={t("form.note")} {...messageField(m)} readOnly={readOnly} data-testid="thread-message" />
          <Details m={m} readOnly={readOnly} />
          {failure ? <FieldError role="alert">{failure}</FieldError> : null}
          {phone ? <FormActions label={t("new")}>{buttons}</FormActions> : <div className="thread-form-foot">{buttons}</div>}
        </form>
      )}
    </Frame>
  );
}
