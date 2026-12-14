/* /p/:slug/scheduled/:id (CL-497 S6): one scheduled task with what it asks, its counter (runs AND skips) and the history of its runs, newest first: the slot, what became of it, why it was skipped,
   the agent's one line, and links to what the run made. Read by any signed-in person. */
import { Link, useParams } from "react-router-dom";
import type { ProjectOut, ScheduledRunOut } from "../api/types";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { Crumbs } from "../components/Crumbs";
import { useProjectPageCrumbs } from "../components/projectCrumbs";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../components/board/ArchivedProject";
import { Button, Card, Chip } from "../components/primitives";
import { useAgentNames } from "../api/automations";
import { useScheduledRuns, useScheduledTasks } from "../api/scheduled";
import { PRODUCE_LABEL, useWhen } from "../components/scheduled/shared";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { Notice } from "../components/Notice";
import ScheduledTaskPhone from "../mobile/pages/ScheduledTask";
import { useSession } from "../state/session";
import "../components/board/board.css";
import "../components/scheduled/scheduled.css";
import { Time } from "../components/Time";

/* Literal keys (no template), so the i18n key check sees each one. */
export const RUN_STATE: Record<ScheduledRunOut["state"], string> = {
  pending: "scheduled.run.pending", running: "scheduled.run.running", done: "scheduled.run.done", nothing: "scheduled.run.nothing", failed: "scheduled.run.failed", skipped: "scheduled.run.skipped", timed_out: "scheduled.run.timed_out",
};
export const REASON: Record<string, string> = {
  paused: "scheduled.reason.paused", dispatch_paused: "scheduled.reason.dispatch_paused", agent_busy: "scheduled.reason.agent_busy", agent_not_running: "scheduled.reason.agent_not_running",
  agent_disabled: "scheduled.reason.agent_disabled", agent_not_lead: "scheduled.reason.agent_not_lead", agent_external: "scheduled.reason.agent_external", agent_not_in_project: "scheduled.reason.agent_not_in_project",
  agent_unknown: "scheduled.reason.agent_unknown", lane_gone: "scheduled.reason.lane_gone", previous_run_open: "scheduled.reason.previous_run_open", hourly_cap: "scheduled.reason.hourly_cap", daily_cap: "scheduled.reason.daily_cap",
  missed: "scheduled.reason.missed", switch_off: "scheduled.reason.switch_off", task_off: "scheduled.reason.task_off", max_run: "scheduled.reason.max_run",
};

function RunCard({ run, slug, when, zone }: { run: ScheduledRunOut; slug: string; when: (iso: string | null) => string; zone: string }) {
  const { t } = useT();
  const reason = run.reason ? (REASON[run.reason] ? t(REASON[run.reason]) : run.reason) : null;
  return (
    <Card as="article" aria-label={when(run.dueAt)} data-testid="scheduled-run" data-state={run.state}>
      <Card.Body>
        <div className="scheduled-run">
          <div className="cluster scheduled-run-head">
            <Chip>{t(RUN_STATE[run.state])}</Chip>
            <Time className="scheduled-name" iso={run.dueAt} kind="future" zone={zone} />
          </div>
          {reason ? <p className="scheduled-meta" data-testid="scheduled-run-reason">{reason}{run.note ? `: ${run.note}` : ""}</p> : null}
          {run.summary ? <p data-testid="scheduled-run-summary">{run.summary}</p> : null}
          {run.outputs.length > 0 ? (
            <p className="scheduled-meta">
              {t("scheduled.run.made")}
              {run.outputs.map((o) => (
                <Link key={`${o.kind}-${o.id}`} to={o.kind === "ticket" ? `/t/${o.key}` : `/p/${slug}/reports/${o.key}`} data-testid="scheduled-run-output"> {o.kind === "ticket" ? String(o.key) : t("scheduled.run.report", { n: String(o.key) })}</Link>
              ))}
            </p>
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}

/* CL-474: under 40rem the phone view (src/mobile) shows the task and its runs as rows; the desktop page below is unchanged. */
export default function ScheduledTaskPage() {
  return usePageLayout() ? <ScheduledTaskPhone /> : <DesktopGate />;
}

/** The project is there, the list answered, and the task in the address is not in it (any more). */
const isGone = (state: string, loaded: unknown, task: unknown): boolean => state !== "missing" && state !== "error" && Boolean(loaded) && !task;

/* CL-610.11: a scheduled task that does not exist gets ONE block under the project's tabs (what is wrong, and the way back), not the sentence above an empty "Runs" list. */
function TaskGone({ slug, archived }: { slug: string; archived: ProjectOut | null }) {
  const { t } = useT();
  return (
    <main data-testid="page-scheduled-task">
      <div className="page">
        <ProjectTabs slug={slug} search="" current="scheduled" archived={archived} />
        <Notice title={t("scheduled.gone.title")} text={t("scheduled.form.gone")} way={{ label: t("scheduled.gone.back"), to: `/p/${slug}/scheduled` }} testId="scheduled-gone" />
      </div>
    </main>
  );
}

/* The desktop page, or the one block when the task is gone. It asks the same two reads as the page (the same cache entries), so nothing is fetched twice. */
function DesktopGate() {
  const { slug = "", id = "" } = useParams();
  const project = useProjectState(slug);
  const list = useScheduledTasks(slug);
  const task = list.data?.tasks.find((x) => x.id === id);
  return isGone(project.state, list.data, task) ? <TaskGone slug={slug} archived={project.archived} /> : <DesktopTask />;
}

/** The task's own Edit, as its row in the list has it (CL-610.11): "Edit" for who may change it, "View" for everyone else (the form is read only then). Nothing until the task is known. */
function EditTask({ slug, id, writable }: { slug: string; id: string | undefined; writable: boolean }) {
  const { t } = useT();
  if (!id) return null;
  return <Button size="sm" to={`/p/${slug}/scheduled/${id}/edit`} data-testid="scheduled-task-edit">{writable ? t("scheduled.edit") : t("scheduled.view")}</Button>;
}

function DesktopTask() {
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
  const crumbs = useProjectPageCrumbs(slug, { label: t("scheduled.page"), path: `/p/${slug}/scheduled` }, task?.name);
  return (
    <main data-testid="page-scheduled-task">
      <div className="page">
        {project.state === "missing" ? (
          <ProjectNotFound text={t("scheduled.notFound")} />
        ) : project.state === "error" ? (
          <ProjectLookupError onRetry={project.retry} />
        ) : (
          <>
            <ProjectTabs slug={slug} search="" current="scheduled" archived={project.archived} />
            {project.archived ? <ArchivedBanner project={project.archived} /> : null}
            <section className="scheduled-page" aria-label={task?.name ?? t("scheduled.page")}>
              <div className="cluster scheduled-actions">
                <Crumbs items={crumbs} />
                <span className="grow" />
                <EditTask slug={slug} id={task?.id} writable={isAdmin && project.state === "active"} />
              </div>
              <LoadError query={list} what={t("scheduled.loadError")} />
              {list.isPending ? <p role="status">{t("common.loading")}</p> : null}
              {list.data && !task ? <p role="alert">{t("scheduled.form.gone")}</p> : null}
              {task ? (
                <Card as="section" aria-label={task.name}>
                  <Card.Body>
                    <p className="scheduled-name">{task.name}</p>
                    <p className="scheduled-words">{task.scheduleText}</p>
                    <p className="scheduled-meta" data-testid="scheduled-zone">{t("scheduled.zone", { zone })}</p>
                    <p className="scheduled-chips">
                      <Chip>{t("scheduled.card.agent", { agent: task.agent === "@lead" ? t("scheduled.form.agent.lead") : task.agent.startsWith("builder:") ? t("scheduled.agent.builder", { lane: task.agent.slice(8) }) : nameOf(task.agent) })}</Chip>
                      <Chip>{t(task.state === "on" ? "scheduled.state.on" : task.state === "off" ? "scheduled.state.off" : "scheduled.state.draft")}</Chip>
                      {task.mayProduce.length === 0 ? <Chip>{t("scheduled.produce.none")}</Chip> : task.mayProduce.map((p) => <Chip key={p}>{t(PRODUCE_LABEL[p])}</Chip>)}
                    </p>
                    <p className="scheduled-meta">{task.nextRunAt ? t("scheduled.card.next", { when: when(task.nextRunAt) }) : t("scheduled.card.next.none")}</p>
                    {c ? <p className="scheduled-meta" data-testid="scheduled-counter">{t("scheduled.card.counter", { runs: c.hourRuns, skips: c.hourSkips, dayRuns: c.dayRuns, daySkips: c.daySkips })}</p> : null}
                    <p className="scheduled-group-title">{t("scheduled.task.request")}</p>
                    <p className="scheduled-instruction" data-testid="scheduled-instruction-text">{task.instruction}</p>
                  </Card.Body>
                </Card>
              ) : null}
              <section className="scheduled-group" aria-label={t("scheduled.runs.title")}>
                <p className="scheduled-group-title">{t("scheduled.runs.title")}</p>
                {runs.data && runs.data.runs.length === 0 ? <p className="scheduled-hint">{t("scheduled.runs.empty")}</p> : null}
                {runs.data?.runs.map((r) => <RunCard key={r.id} run={r} slug={slug} when={when} zone={zone} />)}
              </section>
            </section>
          </>
        )}
      </div>
    </main>
  );
}
