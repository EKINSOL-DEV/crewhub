/* The reports of one project, newest first (CL-498): a source filter, the cards, "Load more". The same list on the desktop and on a phone. */
import { useSearchParams } from "react-router-dom";
import type { ReportSource } from "../../api/types";
import { useT } from "../../i18n";
import { LoadError } from "../LoadError";
import { Icon } from "../Icon";
import { Button, Field } from "../primitives";
import { useToast } from "../Toast";
import { useExportReports, useReports } from "../../api/reports";
import { REPORT_SOURCES, ReportCard } from "./ReportParts";

export function ReportList({ slug }: { slug: string }) {
  const { t } = useT();
  const [params, setParams] = useSearchParams();
  const asked = params.get("source");
  const source: ReportSource | "" = REPORT_SOURCES.includes(asked as ReportSource) ? (asked as ReportSource) : "";
  const archived = params.get("show") === "archived";
  const list = useReports(slug, source, archived);
  const reports = list.data?.pages.flatMap((p) => p.reports) ?? [];
  const archivedCount = list.data?.pages[0]?.archivedCount ?? 0;
  const exporting = useExportReports(slug);
  const { toastError } = useToast();
  const setShow = (show: string) => setParams((cur) => { const next = new URLSearchParams(cur); if (show) next.set("show", show); else next.delete("show"); return next; }, { replace: true });
  return (
    <section aria-label={t("reports.list")} data-testid="report-list">
      <div className="reports-toolbar">
        <Field
          control="select"
          size="sm"
          label={t("reports.filter.source")}
          value={source}
          onChange={(e) => setParams((cur) => { const next = new URLSearchParams(cur); if (e.target.value) next.set("source", e.target.value); else next.delete("source"); return next; }, { replace: true })}
        >
          <option value="">{t("reports.filter.any")}</option>
          {REPORT_SOURCES.map((s) => <option key={s} value={s}>{t(`reports.source.${s}`)}</option>)}
        </Field>
        <Field control="select" size="sm" label={t("reports.filter.show")} value={archived ? "archived" : ""} onChange={(e) => setShow(e.target.value)}>
          <option value="">{t("reports.filter.live")}</option>
          <option value="archived">{t("reports.filter.archived", { n: archivedCount })}</option>
        </Field>
        <Button size="sm" icon={<Icon name="download" size="sm" />} disabled={exporting.isPending} onClick={() => exporting.mutate(undefined, { onError: toastError })}>{t("reports.export")}</Button>
      </div>
      <LoadError query={list} what={t("reports.loadError")} />
      <div className="report-list">
        {reports.map((r) => <ReportCard key={r.id} report={r} />)}
      </div>
      {list.isSuccess && reports.length === 0 ? (
        <div className="empty board-state" data-testid="reports-empty">
          <span className="empty-title">{t(archived ? "reports.empty.archivedTitle" : "reports.empty.title")}</span>
          <span className="empty-text">{t(archived ? "reports.empty.archivedText" : "reports.empty.text")}</span>
        </div>
      ) : null}
      {list.hasNextPage ? (
        <div className="list-more">
          <Button size="sm" disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{t("reports.more")}</Button>
        </div>
      ) : null}
    </section>
  );
}
