/* /p/:slug/reports, /p/:slug/reports/new and /p/:slug/reports/:number (CL-498): the project's reports. The list, the report with its comments and the form
   are the same parts on the desktop and on a phone; only the chrome differs (the project header and tabs, or the app bar's section menu), picked once
   by `usePageLayout` like every project page. */
import { useMemo, useState, type ReactNode } from "react";
import { useParams } from "react-router-dom";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { useProjectsAuthed } from "../components/board/queries";
import { Icon } from "../components/Icon";
import { Crumbs } from "../components/Crumbs";
import { Button } from "../components/primitives";
import { ReportForm } from "../components/reports/ReportForm";
import { ReportList } from "../components/reports/ReportList";
import { useReport } from "../api/reports";
import { ReportView } from "../components/reports/ReportView";
import type { RichDoc } from "../components/richtext/RichTextEditor";
import { Notice } from "../components/Notice";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useProjectPageCrumbs } from "../components/projectCrumbs";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { useProjectBar } from "../mobile/projectBar";
import "../components/board/board.css";
import "../components/reports/reports.css";
import { NO_ACTION } from "../mobile/appbar";

function PhoneChrome({ slug, children, add }: { slug: string; children: ReactNode; add: boolean }) {
  const { t } = useT();
  const plus = useMemo(
    () => (add ? <Button variant="primary" size="sm" iconOnly to={`/p/${slug}/reports/new`} icon={<Icon name="plus" />} aria-label={t("reports.new")} /> : NO_ACTION),
    [add, slug, t],
  );
  useProjectBar({ slug, current: "reports", archived: null, search: "", end: plus });
  return <main className="reports-phone" data-testid="page-reports"><div className="page">{children}</div></main>;
}

function Chrome({ slug, children, add = false }: { slug: string; children: ReactNode; add?: boolean }) {
  const phone = usePageLayout();
  const { t } = useT();
  const projects = useProjectsAuthed();
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  const body = missing ? (
    <ProjectNotFound />
  ) : (
    children
  );
  if (phone) return <PhoneChrome slug={slug} add={add && !missing}>{body}</PhoneChrome>;
  return (
    <main data-testid="page-reports">
      <div className="page">
        {missing ? null : (
          <>
            <ProjectTabs slug={slug} search="" current="reports" />
          </>
        )}
        {missing ? body : (
          <>
            {add ? (
              <div className="reports-toolbar reports-toolbar-end">
                <Button variant="primary" to={`/p/${slug}/reports/new`} icon={<Icon name="plus" size="sm" />}>{t("reports.new")}</Button>
              </div>
            ) : null}
            {body}
          </>
        )}
      </div>
    </main>
  );
}

export default function ReportsPage() {
  const { slug = "" } = useParams();
  return <Chrome slug={slug} add><ReportList slug={slug} /></Chrome>;
}

/* The page has its own title like the other form pages (the new ticket page, the scheduled form): the crumbs to the list, then the heading. */
export function NewReportPage() {
  const { slug = "" } = useParams();
  const { t } = useT();
  const crumbs = useProjectPageCrumbs(slug, { label: t("board.tab.reports"), path: `/p/${slug}/reports` }, t("reports.new"));
  return (
    <Chrome slug={slug}>
      <Crumbs items={crumbs} />
      <h1 className="page-title">{t("reports.new")}</h1>
      <ReportForm slug={slug} />
    </Chrome>
  );
}

export function ReportPage() {
  const { t } = useT();
  const { slug = "", number = "" } = useParams();
  const report = useReport(slug, Number(number));
  /* The comment being typed lives here, above the phone/desktop layout switch (it remounts the report), so the switch does not lose it, as on a ticket's page. */
  const [draftOf, setDraftOf] = useState<{ key: string; doc: RichDoc | null }>({ key: `${slug}/${number}`, doc: null });
  const draft = { doc: draftOf.key === `${slug}/${number}` ? draftOf.doc : null, setDoc: (doc: RichDoc | null) => setDraftOf({ key: `${slug}/${number}`, doc }) };
  return (
    <Chrome slug={slug}>
      {report.isSuccess ? <ReportView report={report.data.report} draft={draft} /> : null}
      {report.isError ? (
        <Notice title={t("reports.notFound.title")} text={t("reports.notFound.text")} way={{ label: t("reports.notFound.back"), to: `/p/${slug}/reports` }} alert={false} testId="report-missing" />
      ) : null}
    </Chrome>
  );
}
