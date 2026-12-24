/* One report (CL-498): title, who made it, the summary as the lede, the body (the renderer of a ticket description), its files, its earlier versions, its comments.
   An archived report says so and can be restored; the author or an admin archives or restores it. */
import type { ReportOut } from "../../api/types";
import type { RichDoc } from "../richtext/RichTextEditor";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Crumbs } from "../Crumbs";
import { useProjectPageCrumbs } from "../projectCrumbs";
import { Button, Chip } from "../primitives";
import { useToast } from "../Toast";
import { AttachmentList } from "../ticket/AttachmentList";
import { reportKeys } from "../../api/keys";
import { FilesOf, RichView } from "../ticket/Rich";
import { useArchiveReport } from "../../api/reports";
import { ReportComments } from "./ReportComments";
import { ReportHistory } from "./ReportHistory";
import { ReportMeta } from "./ReportParts";

export function ReportView({ report, draft }: { report: ReportOut; draft?: { doc: RichDoc | null; setDoc: (doc: RichDoc | null) => void } }) {
  const { t } = useT();
  const { principal, isAdmin } = useSession();
  const { toastError } = useToast();
  const archive = useArchiveReport(report.project.slug, report.number);
  const archived = report.archivedAt !== null;
  const mayChange = principal !== null && (isAdmin || principal.id === report.author.id);
  const crumbs = useProjectPageCrumbs(report.project.slug, { label: t("board.tab.reports"), path: `/p/${report.project.slug}/reports` }, report.title);
  return (
    <article className="report-page" data-testid="report-page" data-report={report.number} data-archived={archived || undefined}>
      <Crumbs items={crumbs} />
      <header className="report-head">
        <p className="report-kicker muted text-sm">{t("reports.number", { n: report.number })}{archived ? <> <Chip data-testid="report-archived">{t("reports.archived")}</Chip></> : null}</p>
        <h1 className="page-title report-title">{report.title}</h1>
        <ReportMeta report={report} />
        <p className="report-lede">{report.summary}</p>
      </header>
      {report.body ? <FilesOf attachments={report.attachments}><RichView body={report.body} className="report-body prose" /></FilesOf> : null}
      <AttachmentList attachments={report.attachments} home="report" refresh={[reportKeys.one(report.project.slug, report.number), reportKeys.comments(report.project.slug, report.number)]} />
      <ReportHistory slug={report.project.slug} number={report.number} />
      <ReportComments slug={report.project.slug} number={report.number} draft={draft} />
      <div className="report-foot">
        {mayChange ? (
          <Button variant="ghost" size="sm" disabled={archive.isPending} onClick={() => archive.mutate(archived, { onError: toastError })}>
            {t(archived ? "reports.restore" : "reports.archive")}
          </Button>
        ) : null}
      </div>
    </article>
  );
}
