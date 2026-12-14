/* The New report form (CL-498): a title, a summary (both one line, counted) and the report's text in the same editor as a ticket. */
import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";
import { useT } from "../../i18n";
import { FormActions } from "../../mobile/flow";
import { MOBILE, useMedia } from "../../state/media";
import { MissingHint, reportChecks } from "../MissingHint";
import { Button, Card, Field } from "../primitives";
import { REPORT_MAX_ATTACHMENTS } from "../richtext/profiles";
import RichTextEditor, { type RichDoc } from "../richtext/RichTextEditor";
import { useToast } from "../Toast";
import { isEmptyDoc } from "../ticket/Rich";
import { useCreateReport } from "../../api/reports";
import { reportPath } from "./ReportParts";

export const TITLE_MAX = 120;
export const SUMMARY_MAX = 500;

/* The foot of the form. A phone: the shared bottom bar (Cancel left, the one primary right, what is missing as its first row). A desktop: the form's own row, unchanged. */
function ReportFooter({ phone, ready, checks, onCancel }: Readonly<{ phone: boolean; ready: boolean; checks: ReturnType<typeof reportChecks>; onCancel: () => void }>) {
  const { t } = useT();
  if (phone) {
    return (
      <FormActions label={t("reports.new")} hint={<MissingHint checks={checks} />}>
        <Button onClick={onCancel}>{t("reports.form.cancel")}</Button>
        <Button variant="primary" type="submit" disabled={!ready}>{t("reports.form.create")}</Button>
      </FormActions>
    );
  }
  return (
    <div className="report-form-actions">
      <MissingHint checks={checks} />
      <Button variant="ghost" onClick={onCancel}>{t("reports.form.cancel")}</Button>
      <Button variant="primary" type="submit" disabled={!ready}>{t("reports.form.create")}</Button>
    </div>
  );
}

export function ReportForm({ slug }: { slug: string }) {
  const { t } = useT();
  const navigate = useNavigate();
  const { toast, toastError } = useToast();
  const create = useCreateReport(slug);
  const [title, setTitle] = useState("");
  const [summary, setSummary] = useState("");
  const [doc, setDoc] = useState<RichDoc | null>(null);
  const [uploading, setUploading] = useState(false);
  const phone = useMedia(MOBILE);
  const ready = title.trim() !== "" && summary.trim() !== "" && !uploading && !create.isPending;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (!ready) return;
    create.mutate(
      { title: title.trim(), summary: summary.trim(), body: isEmptyDoc(doc) ? null : doc },
      {
        onSuccess: (made) => {
          toast(t("reports.form.created"));
          void navigate(reportPath(slug, made.report.number));
        },
        onError: toastError,
      },
    );
  }
  return (
    <Card as="form" className="report-form" onSubmit={submit} aria-label={t("reports.new")} data-testid="report-form">
      <Field
        label={t("reports.form.title")}
        hint={t("reports.form.titleHint", { max: TITLE_MAX })}
        value={title}
        maxLength={TITLE_MAX}
        onChange={(e) => setTitle(e.target.value.replace(/[\r\n]+/g, " "))}
        autoFocus
      />
      <Field
        control="textarea"
        rows={2}
        label={t("reports.form.summary")}
        hint={t("reports.form.summaryHint", { max: SUMMARY_MAX, n: summary.length })}
        value={summary}
        maxLength={SUMMARY_MAX}
        onChange={(e) => setSummary(e.target.value.replace(/[\r\n]+/g, " "))}
      />
      <div className="report-form-body">
        <span className="label">{t("reports.form.body")}</span>
        <div className="editor">
          <div className="editor-content" role="group" aria-label={t("reports.form.body")}>
            <RichTextEditor profile="ticket" maxAttachments={REPORT_MAX_ATTACHMENTS} value={doc} onChange={setDoc} placeholder={t("reports.form.bodyPlaceholder")} onUploadingChange={setUploading} />
          </div>
        </div>
      </div>
      <ReportFooter phone={phone} ready={ready} checks={reportChecks(title, summary, uploading)} onCancel={() => void navigate(`/p/${slug}/reports`)} />
    </Card>
  );
}
