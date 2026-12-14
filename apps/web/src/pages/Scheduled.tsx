/* /p/:slug/scheduled (CL-497 S6): the project's scheduled tasks, its OWN switch (default off), the leads' proposals, the templates and "New task" (a talk with the project's lead). Owners and admins
   switch, edit and delete; members read. A 409 `version_conflict` reloads the list and says so. The times are the SERVER's zone (one per install), said once on the page. */
import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import type { ScheduledTaskOut } from "../api/types";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../components/board/ArchivedProject";
import { useProjectsAuthed } from "../components/board/queries";
import { Button, Card, Chip, Field, Menu } from "../components/primitives";
import { useAgentNames } from "../api/automations";
import { DeleteConfirm, ProposalButtons } from "../components/automations/RuleButtons";
import { useConflictFail, useRuleList } from "../components/automations/useRuleList";
import { ConflictNotice } from "../components/automations/ConflictNotice";
import { useAskLead } from "../components/scheduled/askLead";
import {
  bodyOf, useDeclineScheduledProposal, useDeleteScheduledTask, useOpenScheduledProposal, usePutScheduledSettings, usePutScheduledTask, useScheduledTasks,
} from "../api/scheduled";
import { PRODUCE_LABEL, useWhen } from "../components/scheduled/shared";
import { TEMPLATES } from "../components/scheduled/words";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import ScheduledPhone from "../mobile/pages/Scheduled";
import { useSession } from "../state/session";
import "../components/board/board.css";
import "../components/scheduled/scheduled.css";

/* Literal keys (no template), so the i18n key check sees each one. */
const STATE_LABEL = { draft: "scheduled.state.draft", on: "scheduled.state.on", off: "scheduled.state.off" } as const;
const TEMPLATE_NAME = { daily: "scheduled.template.daily.name", weekly: "scheduled.template.weekly.name", stalled: "scheduled.template.stalled.name", release: "scheduled.template.release.name" } as const;

function TaskCard({ task, slug, zone, canWrite, agentName, onConflict }: { task: ScheduledTaskOut; slug: string; zone: string; canWrite: boolean; agentName: string; onConflict: () => void }) {
  const { t } = useT();
  const put = usePutScheduledTask(slug);
  const del = useDeleteScheduledTask(slug);
  const [asking, setAsking] = useState(false);
  const when = useWhen(zone);
  const on = task.state === "on";
  const state = t(STATE_LABEL[task.state === "on" || task.state === "off" ? task.state : "draft"]);
  const fail = useConflictFail(onConflict);
  const c = task.counts;
  return (
    <Card as="article" aria-label={task.name} data-testid="scheduled-task" data-task={task.id} data-state={task.state}>
      <Card.Body>
        <div className="scheduled-card">
          <div>
            <p className="scheduled-name">{task.name}</p>
            <p className="scheduled-words">{task.scheduleText}</p>
            <p className="scheduled-chips">
              <Chip>{t("scheduled.card.agent", { agent: agentName })}</Chip>
              {canWrite ? null : <Chip>{state}</Chip>}
              {task.mayProduce.length === 0 ? <Chip>{t("scheduled.produce.none")}</Chip> : task.mayProduce.map((p) => <Chip key={p}>{t(PRODUCE_LABEL[p])}</Chip>)}
            </p>
            <p className="scheduled-meta">{task.nextRunAt ? t("scheduled.card.next", { when: when(task.nextRunAt) }) : t("scheduled.card.next.none")}</p>
            <p className="scheduled-meta">{task.lastRunAt ? t("scheduled.card.last", { when: when(task.lastRunAt) }) : t("scheduled.card.last.none")}</p>
            {c ? <p className="scheduled-meta" data-testid="scheduled-counter">{t("scheduled.card.counter", { runs: c.hourRuns, skips: c.hourSkips, dayRuns: c.dayRuns, daySkips: c.daySkips })}</p> : null}
          </div>
          <div className="scheduled-controls">
            {canWrite ? (
              <Field control="checkbox" label={state} aria-label={t("scheduled.toggle", { name: task.name, state })} checked={on} disabled={put.isPending || task.state === "draft"}
                onChange={(e) => put.mutate({ id: task.id, body: bodyOf(task, e.target.checked ? "on" : "off"), version: task.version }, { onError: fail })} data-testid="scheduled-toggle" />
            ) : null}
            <Button size="sm" variant="ghost" to={`/p/${slug}/scheduled/${task.id}`} data-testid="scheduled-history">{t("scheduled.card.history")}</Button>
            <Button size="sm" variant="ghost" to={`/p/${slug}/scheduled/${task.id}/edit`} data-testid="scheduled-edit">{canWrite ? t("scheduled.edit") : t("scheduled.view")}</Button>
            {canWrite ? (
              <Menu
                trigger="more"
                name={t("scheduled.more", { name: task.name })}
                items={[{ label: t("scheduled.delete"), danger: true, onSelect: () => setAsking(true) }]}
              />
            ) : null}
          </div>
          {asking && canWrite ? (
            <DeleteConfirm className="scheduled-confirm" ask={t("scheduled.delete.ask", { name: task.name })} testId="scheduled-delete-confirm" del={del} target={{ id: task.id, version: task.version }} fail={fail}
              words={{ confirm: t("scheduled.delete.confirm"), cancel: t("scheduled.delete.cancel"), deleted: t("scheduled.deleted") }} onClose={() => setAsking(false)} />
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}

/* A lead's proposal: who proposed it, why, and the task in words. Only an admin opens it (into a draft in the form) or declines it; members read. */
function ProposalCard({ p, slug, canWrite, byName, onConflict }: { p: ScheduledTaskOut; slug: string; canWrite: boolean; byName: string; onConflict: () => void }) {
  const { t } = useT();
  const navigate = useNavigate();
  const open = useOpenScheduledProposal(slug);
  const decline = useDeclineScheduledProposal(slug);
  const fail = useConflictFail(onConflict);
  return (
    <Card as="article" aria-label={p.name} data-testid="scheduled-proposal" data-task={p.id}>
      <Card.Body>
        <div className="scheduled-card">
          <div>
            <p className="scheduled-chips"><Chip>{t("scheduled.proposal.by", { name: byName })}</Chip></p>
            <p className="scheduled-name">{p.name}</p>
            {p.reason ? <p className="scheduled-words">{t("scheduled.proposal.reason", { reason: p.reason })}</p> : null}
            <p className="scheduled-meta">{p.scheduleText}</p>
          </div>
          {canWrite ? (
            <div className="scheduled-controls">
              <ProposalButtons target={p} testIds={{ open: "scheduled-proposal-open", decline: "scheduled-proposal-decline" }} open={open} decline={decline} fail={fail} opened={(r) => navigate(`/p/${slug}/scheduled/${r.task.id}/edit`)}
                words={{ open: t("scheduled.proposal.open"), decline: t("scheduled.proposal.decline"), declined: t("scheduled.proposal.declined") }} />
            </div>
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}

/* CL-474: under 40rem the phone view (src/mobile) shows the tasks as rows; the desktop page below is unchanged. */
export default function ScheduledPage() {
  return usePageLayout() ? <ScheduledPhone /> : <DesktopScheduled />;
}

function DesktopScheduled() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const { isAdmin } = useSession();
  const project = useProjectState(slug);
  const projects = useProjectsAuthed();
  const info = projects.data?.projects.find((p) => p.slug === slug);
  const list = useScheduledTasks(slug);
  const putSettings = usePutScheduledSettings(slug);
  const nameOf = useAgentNames(isAdmin);
  const askLead = useAskLead(info?.name ?? slug, info?.lead.id);
  const missing = project.state === "missing";
  /* An archived project's tasks are shown and read-only (the server refuses a write there), as for a member. */
  const writable = isAdmin && project.state === "active";
  const tasks = list.data?.tasks ?? [];
  const proposals = list.data?.proposals ?? [];
  const settings = list.data?.settings;
  const { conflict, setConflict, setEnabled } = useRuleList({ putSettings, settings });
  const zone = list.data?.zone ?? "UTC";
  const enabled = settings?.enabled === true;
  const agentName = (id: string) => (id === "@lead" ? t("scheduled.form.agent.lead") : id.startsWith("builder:") ? t("scheduled.agent.builder", { lane: id.slice(8) }) : nameOf(id));

  const templates = writable ? (
    <section className="scheduled-group" aria-label={t("scheduled.templates.title")} data-testid="scheduled-templates">
      <p className="scheduled-group-title">{t("scheduled.templates.title")}</p>
      <div className="scheduled-templates">
        {TEMPLATES.map((tpl) => (
          <Card as="article" key={tpl.id} aria-label={t(TEMPLATE_NAME[tpl.id])}>
            <Card.Body>
              <div className="scheduled-template">
                <p className="scheduled-name">{t(TEMPLATE_NAME[tpl.id])}</p>
                <div><Button size="sm" to={`/p/${slug}/scheduled/new?template=${tpl.id}`} data-testid={`scheduled-template-${tpl.id}`}>{t("scheduled.templates.use")}</Button></div>
              </div>
            </Card.Body>
          </Card>
        ))}
      </div>
    </section>
  ) : null;

  return (
    <main data-testid="page-scheduled">
      <div className="page">
        {missing ? (
          <ProjectNotFound text={t("scheduled.notFound")} />
        ) : project.state === "error" ? (
          <ProjectLookupError onRetry={project.retry} />
        ) : (
          <>
            <ProjectTabs slug={slug} search="" current="scheduled" archived={project.archived} />
            {project.archived ? <ArchivedBanner project={project.archived} /> : null}
            <section className="scheduled-page" aria-label={t("scheduled.page")}>
              <LoadError query={list} what={t("scheduled.loadError")} />
              {list.isPending ? <p role="status">{t("common.loading")}</p> : null}
              {conflict ? <ConflictNotice testId="scheduled-conflict" onDismiss={() => setConflict(false)} /> : null}
              {list.data?.paused ? <p className="scheduled-notice" role="status" data-testid="scheduled-paused">{t("scheduled.paused")}</p> : null}
              {settings ? (
                <div className="scheduled-head">
                  <div className="scheduled-switch">
                    {writable ? (
                      <Field control="checkbox" label={t("scheduled.switch", { state: enabled ? t("scheduled.switch.on") : t("scheduled.switch.off") })} checked={enabled} disabled={putSettings.isPending}
                        onChange={(e) => setEnabled(e.target.checked)} data-testid="scheduled-switch" />
                    ) : (
                      <p data-testid="scheduled-switch-readonly">{t("scheduled.switch", { state: enabled ? t("scheduled.switch.on") : t("scheduled.switch.off") })}</p>
                    )}
                    <p className="scheduled-hint">{t("scheduled.switch.hint")}</p>
                    <p className="scheduled-hint" data-testid="scheduled-zone">{t("scheduled.zone", { zone })}</p>
                    {writable || project.archived ? null : <p className="scheduled-hint">{t("scheduled.readOnly")}</p>}
                  </div>
                  {writable ? (
                    <div className="cluster scheduled-actions">
                      {askLead ? <Button variant="primary" onClick={askLead} data-testid="scheduled-new">{t("scheduled.new")}</Button> : null}
                      <Button variant={askLead ? "default" : "primary"} to={`/p/${slug}/scheduled/new`} data-testid="scheduled-new-form">{askLead ? t("scheduled.new.form") : t("scheduled.new")}</Button>
                    </div>
                  ) : null}
                </div>
              ) : null}
              {writable && askLead ? <p className="scheduled-hint">{t("scheduled.new.hint")}</p> : null}
              {proposals.length > 0 ? (
                <section className="scheduled-group" aria-label={t("scheduled.proposals.title")} data-testid="scheduled-proposals">
                  <div>
                    <p className="scheduled-group-title">{t("scheduled.proposals.title")}</p>
                    <p className="scheduled-hint">{t("scheduled.proposals.hint")}</p>
                  </div>
                  {proposals.map((p) => <ProposalCard key={p.id} p={p} slug={slug} canWrite={writable} byName={p.proposedBy ? nameOf(p.proposedBy) : ""} onConflict={() => setConflict(true)} />)}
                </section>
              ) : null}
              {list.data && tasks.length === 0 ? (
                <Card as="section" aria-label={t("scheduled.empty.title")}>
                  <Card.Body><div className="empty"><h2 className="empty-title">{t("scheduled.empty.title")}</h2><p className="empty-text">{t("scheduled.empty.text")}</p></div></Card.Body>
                </Card>
              ) : null}
              {tasks.length > 0 ? (
                <div className="scheduled-list" aria-label={t("scheduled.page")}>
                  {tasks.map((task) => <TaskCard key={task.id} task={task} slug={slug} zone={zone} canWrite={writable} agentName={agentName(task.agent)} onConflict={() => setConflict(true)} />)}
                </div>
              ) : null}
              {list.data ? templates : null}
            </section>
          </>
        )}
      </div>
    </main>
  );
}
