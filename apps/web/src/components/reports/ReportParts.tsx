/* The small parts of the reports UI (CL-498): who made a report (a Chip), its meta line, and one card of the list. Primitives only. */
import { Link } from "react-router-dom";
import type { ReportOut, ReportSource } from "../../api/types";
import { useT } from "../../i18n";
import { Card, Chip } from "../primitives";
import { Time } from "../Time";

export const REPORT_SOURCES: readonly ReportSource[] = ["manual", "agent", "automation", "release", "scheduled"];

export const reportPath = (slug: string, number: number) => `/p/${slug}/reports/${number}`;

/** Who or what made it: the system's kinds are a plain chip (a release, an automation, a task); a person or an agent is a person chip. */
export function SourceChip({ report }: { report: ReportOut }) {
  const { t } = useT();
  return report.source === "manual" || report.source === "agent" ? (
    <Chip.Person person={report.author} data-source={report.source} />
  ) : (
    <Chip data-source={report.source}>{t(`reports.source.${report.source}`)}</Chip>
  );
}

export function ReportMeta({ report }: { report: ReportOut }) {
  const { t } = useT();
  return (
    <div className="report-meta">
      <SourceChip report={report} />
      <Time className="report-time muted" iso={report.createdAt} />
      {report.editedAt ? <span className="muted">{t("reports.edited")}</span> : null}
      <span className="report-count muted">{report.commentCount === 1 ? t("reports.comments.one") : t("reports.comments", { n: report.commentCount })}</span>
    </div>
  );
}

export function ReportCard({ report }: { report: ReportOut }) {
  return (
    <Card as="article" className="report-card" data-report={report.number}>
      <h2 className="report-card-title">
        <Link to={reportPath(report.project.slug, report.number)}>{report.title}</Link>
      </h2>
      <p className="report-summary">{report.summary}</p>
      <ReportMeta report={report} />
    </Card>
  );
}
