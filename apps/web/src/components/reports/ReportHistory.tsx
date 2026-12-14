/* The earlier versions of a report (CL-498 S9): a folded Card; each version shows who replaced it and when, then the title, the summary and the text it had. */
import { useT } from "../../i18n";
import { Card } from "../primitives";
import { RichView } from "../ticket/Rich";
import { useReportRevisions } from "../../api/reports";
import { Time } from "../Time";

export function ReportHistory({ slug, number }: { slug: string; number: number }) {
  const { t } = useT();
  const list = useReportRevisions(slug, number);
  const revisions = list.data?.revisions ?? [];
  if (revisions.length === 0) return null;
  return (
    <Card variant="accordion" className="report-history" data-testid="report-history">
      <Card.Summary title={t("reports.history.title", { n: revisions.length })} />
      <Card.Body>
        <ol className="report-revisions">
          {revisions.map((r) => (
            <li key={r.id} className="report-revision">
              <p className="muted text-sm report-revision-head">{t("reports.history.version", { n: r.version, name: r.actor.displayName })} · <Time iso={r.ts} kind="moment" /></p>
              <h3 className="report-revision-title">{r.title}</h3>
              <p className="report-summary">{r.summary}</p>
              <RichView body={r.body} className="prose prose-sm" />
            </li>
          ))}
        </ol>
      </Card.Body>
    </Card>
  );
}
