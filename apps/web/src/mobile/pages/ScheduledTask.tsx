/* One scheduled task on a phone (CL-497 S7): what it asks, its counter (runs AND skips) and the history of its runs as rows, newest first. Read by any signed-in person. The app bar is the project's. */
import { Link, useParams } from "react-router-dom";
import type { ScheduledRunOut } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../../components/board/ArchivedProject";
import { Chip } from "../../components/primitives";
import { useAgentNames } from "../../api/automations";
import { useScheduledRuns, useScheduledTasks } from "../../api/scheduled";
import { PRODUCE_LABEL, useWhen } from "../../components/scheduled/shared";
import { REASON, RUN_STATE } from "../../pages/ScheduledTask";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Notice, Unless } from "../../components/Notice";
import { useProjectBar } from "../projectBar";
import "../phone.css";
import "../../components/board/board.css";
import "../../components/scheduled/scheduled.css";
import "./projectphone.css";
import "./scheduled-phone.css";
import { NO_ACTION } from "../appbar";

/* CL-610.10: the list is loaded and this task is not in it. Then the page is the notice alone, without the Runs head and "No run yet". */
function isGone(loaded: unknown, task: unknown): boolean {
  return Boolean(loaded) && !task;
}

function RunRow({ run, slug, when }: { run: ScheduledRunOut; slug: string; when: (iso: string | null) => string }) {
  const { t } = useT();
  const reason = run.reason ? (REASON[run.reason] ? t(REASON[run.reason]) : run.reason) : null;
  return (
    <li className="phone-row" data-testid="scheduled-run" data-state={run.state}>
      <div className="row-stack">
        <span className="row-stack-title">{when(run.dueAt)}</span>
        <span className="row-stack-meta">{[reason ? `${reason}${run.note ? `: ${run.note}` : ""}` : "", run.summary ?? ""].filter(Boolean).join(" · ")}</span>
        {run.outputs.length > 0 ? (
          <span className="phone-run-links">
            {run.outputs.map((o) => (
              <Link key={`${o.kind}-${o.id}`} to={o.kind === "ticket" ? `/t/${o.key}` : `/p/${slug}/reports/${o.key}`} data-testid="scheduled-run-output">{o.kind === "ticket" ? String(o.key) : t("scheduled.run.report", { n: String(o.key) })}</Link>
            ))}
          </span>
        ) : null}
      </div>
      <Chip>{t(RUN_STATE[run.state])}</Chip>
    </li>
  );
}

export default function ScheduledTaskPhone() {
  const { t } = useT();
  const { slug = "", id = "" } = useParams();
  const { isAdmin } = useSession();
  const project = useProjectState(slug);
  const list = useScheduledTasks(slug);
  const runs = useScheduledRuns(slug, id);
  const nameOf = useAgentNames(isAdmin);
  const task = list.data?.tasks.find((x) => x.id === id);
  const zone = list.data?.zone ?? "UTC";
  const when = useWhen(zone);
  const c = task?.counts;
  const gone = isGone(list.data, task);
  useProjectBar({ slug, current: "scheduled", archived: project.archived, search: "", end: NO_ACTION });
  if (project.state === "error") return <main data-testid="page-scheduled-task"><ProjectLookupError onRetry={project.retry} /></main>;
  if (project.state === "missing") return <main data-testid="page-scheduled-task"><div className="empty board-state"><span className="empty-title">{t("board.notFound.title")}</span><span className="empty-text">{t("scheduled.notFound")}</span></div></main>;
  return (
    <main data-testid="page-scheduled-task">
      <div className="phone-page phone-project phone-scheduled" aria-label={task?.name ?? t("scheduled.page")}>
        {project.archived ? <ArchivedBanner project={project.archived} /> : null}
        <LoadError query={list} what={t("scheduled.loadError")} />
        {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        <Unless when={!gone}><Notice title={t("scheduled.gone.title")} text={t("scheduled.form.gone")} way={{ label: t("scheduled.gone.back"), to: `/p/${slug}/scheduled` }} testId="scheduled-gone" /></Unless>
        {task ? (
          <div className="phone-block">
            <p className="scheduled-name">{task.name}</p>
            <p>{task.scheduleText}</p>
            <p className="scheduled-meta" data-testid="scheduled-zone">{t("scheduled.zone", { zone })}</p>
            <p className="scheduled-chips">
              <Chip>{t("scheduled.card.agent", { agent: task.agent === "@lead" ? t("scheduled.form.agent.lead") : task.agent.startsWith("builder:") ? t("scheduled.agent.builder", { lane: task.agent.slice(8) }) : nameOf(task.agent) })}</Chip>
              <Chip>{t(task.state === "on" ? "scheduled.state.on" : task.state === "off" ? "scheduled.state.off" : "scheduled.state.draft")}</Chip>
              {task.mayProduce.length === 0 ? <Chip>{t("scheduled.produce.none")}</Chip> : task.mayProduce.map((p) => <Chip key={p}>{t(PRODUCE_LABEL[p])}</Chip>)}
            </p>
            {c ? <p className="scheduled-meta" data-testid="scheduled-counter">{t("scheduled.card.counter", { runs: c.hourRuns, skips: c.hourSkips, dayRuns: c.dayRuns, daySkips: c.daySkips })}</p> : null}
            <p className="scheduled-group-title">{t("scheduled.task.request")}</p>
            <p className="scheduled-instruction" data-testid="scheduled-instruction-text">{task.instruction}</p>
          </div>
        ) : null}
        <Unless when={gone}>
        <div className="phone-group-head"><h2>{t("scheduled.runs.title")}</h2></div>
        {runs.data && runs.data.runs.length === 0 ? <p className="phone-hint">{t("scheduled.runs.empty")}</p> : null}
        {runs.data && runs.data.runs.length > 0 ? <ul className="phone-list" aria-label={t("scheduled.runs.title")}>{runs.data.runs.map((r) => <RunRow key={r.id} run={r} slug={slug} when={when} />)}</ul> : null}
        </Unless>
      </div>
    </main>
  );
}
