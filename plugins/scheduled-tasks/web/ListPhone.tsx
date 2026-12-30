/* A project's Scheduled tab on a phone (CL-497 S7, the pattern of CL-474 slice 9c): the project's own switch on top, the leads' proposals and the tasks as the kit's rows (name, the schedule and the next run) with
   the on/off switch on the right and a more button that opens the row's actions in a sheet (Run history, Edit, Delete and its question), the templates as rows, and a + in the app bar for a new task. The same
   hooks, permissions and 409 handling as the desktop page (owners and admins switch, edit and delete; members read). */
import {
  ArchivedBanner, Button, Chip, ConflictNotice, Field, Icon, Link, LoadError, NO_ACTION, ProjectLookupError, ProjectNotFound, ProposalSheet, RowSheet, SwitchOnConfirm,
  type ScheduledTaskOut, useAgentNames, useCallback, useConflictFail, useMemo, useNavigate, useParams, useProjectBar, useProjectsAuthed, useProjectState, useRowSheets,
  useRuleList, useSession, useSwitchOn, useT,
} from "@crewhub/plugin-sdk/pages";
import { useAskLead } from "./askLead";
import { bodyOf, useDeclineScheduledProposal, useDeleteScheduledTask, useOpenScheduledProposal, usePutScheduledSettings, usePutScheduledTask, useScheduledTasks } from "./api";
import { TEMPLATES } from "./words";
import { removedText, scheduledTiming, switchOnWords, useWhen } from "./shared";

const STATE_LABEL = { draft: "scheduled.state.draft", on: "scheduled.state.on", off: "scheduled.state.off" } as const;
const TEMPLATE_NAME = { daily: "scheduled.template.daily.name", weekly: "scheduled.template.weekly.name", stalled: "scheduled.template.stalled.name", release: "scheduled.template.release.name" } as const;

function TaskRow({ task, slug, canWrite, meta, onConflict, onMore }: { task: ScheduledTaskOut; slug: string; canWrite: boolean; meta: string; onConflict: () => void; onMore: (id: string, opener: HTMLElement) => void }) {
  const { t } = useT();
  const fail = useConflictFail(onConflict);
  const put = usePutScheduledTask(slug);
  const on = task.state === "on";
  const state = t(STATE_LABEL[task.state === "on" || task.state === "off" ? task.state : "draft"]);
  const { asking, toggle, answer } = useSwitchOn(task.agentRemoved, (next) => put.mutate({ id: task.id, body: bodyOf(task, next ? "on" : "off"), version: task.version }, { onError: fail }));
  return (
    <>
    <li className="phone-row" data-testid="scheduled-task" data-task={task.id} data-state={task.state}>
      <Link className="row-stack" to={`/p/${slug}/scheduled/${task.id}`} aria-label={`${task.name}. ${meta}`}>
        <span className="row-stack-title">{task.name}</span>
        <span className="row-stack-meta">{meta}</span>
        {task.agentRemoved ? <span className="row-stack-meta" data-testid="scheduled-agent-removed">{removedText(t, task)}</span> : null}
      </Link>
      {canWrite ? (
        <>
          <Field control="checkbox" label={state} aria-label={t("scheduled.toggle", { name: task.name, state })} checked={on} disabled={put.isPending || task.state === "draft"}
            onChange={(e) => toggle(e.target.checked)} data-testid="scheduled-toggle" />
          <Button variant="ghost" size="sm" iconOnly icon={<Icon name="more" />} aria-label={t("scheduled.more", { name: task.name })} aria-haspopup="dialog" onClick={(e) => onMore(task.id, e.currentTarget)} />
        </>
      ) : <Chip>{state}</Chip>}
    </li>
    {asking && canWrite ? <li className="phone-row"><SwitchOnConfirm className="scheduled-confirm" words={switchOnWords(t, task)} edit={`/p/${slug}/scheduled/${task.id}/edit`} testId="scheduled-switch-on" answer={answer} /></li> : null}
    </>
  );
}

export default function ScheduledPhone() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const navigate = useNavigate();
  const { isAdmin } = useSession();
  const project = useProjectState(slug);
  const projects = useProjectsAuthed();
  const info = projects.data?.projects.find((p) => p.slug === slug);
  const list = useScheduledTasks(slug, true);
  const putSettings = usePutScheduledSettings(slug);
  const del = useDeleteScheduledTask(slug);
  const open = useOpenScheduledProposal(slug);
  const decline = useDeclineScheduledProposal(slug);
  const nameOf = useAgentNames(isAdmin);
  const askLead = useAskLead(info?.name ?? slug, info?.lead.id);
  const missing = project.state === "missing";
  /* An archived project's tasks are shown and read-only (the server refuses a write there), as for a member. */
  const writable = isAdmin && project.state === "active";
  const tasks = useMemo(() => list.data?.tasks ?? [], [list.data]);
  const proposals = useMemo(() => list.data?.proposals ?? [], [list.data]);
  const settings = list.data?.settings;
  const zone = list.data?.zone ?? "UTC";
  const timing = scheduledTiming(t, list.data);
  const when = useWhen(zone);
  const enabled = settings?.enabled === true;
  const { conflict, setConflict, fail, setEnabled } = useRuleList({ putSettings, settings });
  const onConflict = useCallback(() => setConflict(true), []);
  const { sheet, opener, onMore, openProposal, rowSheet, proposalSheet, closeStale, close, ask } = useRowSheets(tasks, proposals);

  /* The + is there for owners and admins once the settings are loaded: it asks the lead when the Chat can, else it opens the form. */
  const usable = writable && !!settings;
  const plus = useMemo(
    () => askLead
      ? <Button variant="primary" size="sm" iconOnly onClick={askLead} icon={<Icon name="plus" />} aria-label={t("scheduled.new")} data-testid="scheduled-new" />
      : <Button variant="primary" size="sm" iconOnly to={`/p/${slug}/scheduled/new`} icon={<Icon name="plus" />} aria-label={t("scheduled.new")} data-testid="scheduled-new" />,
    [t, slug, askLead],
  );
  useProjectBar({ slug, current: "scheduled", archived: project.archived, search: "", end: usable ? plus : NO_ACTION });

  if (project.state === "error") return <main data-testid="page-scheduled"><ProjectLookupError onRetry={project.retry} /></main>;
  if (missing) return <main data-testid="page-scheduled"><ProjectNotFound text={t("scheduled.notFound")} /></main>;
  closeStale(!!list.data);
  const metaOf = (x: ScheduledTaskOut) => [x.scheduleText, x.nextRunAt ? timing.next(when(x.nextRunAt), x.id) : ""].filter(Boolean).join(" · ");
  return (
    <main data-testid="page-scheduled">
      <div className="phone-page phone-project phone-scheduled" aria-label={t("scheduled.page")}>
        {project.archived ? <ArchivedBanner project={project.archived} /> : null}
        <LoadError query={list} what={t("scheduled.loadError")} />
        {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        {conflict ? <ConflictNotice testId="scheduled-conflict" onDismiss={() => setConflict(false)} /> : null}
        {timing.notice ? <p className="scheduled-notice" role="status" data-testid={timing.noticeId}>{timing.notice}</p> : null}
        {settings ? (
          <div className="phone-switch">
            {writable ? (
              <Field control="checkbox" label={t("scheduled.switch", { state: enabled ? t("scheduled.switch.on") : t("scheduled.switch.off") })} checked={enabled} disabled={putSettings.isPending} onChange={(e) => setEnabled(e.target.checked)} data-testid="scheduled-switch" />
            ) : (
              <p data-testid="scheduled-switch-readonly">{t("scheduled.switch", { state: enabled ? t("scheduled.switch.on") : t("scheduled.switch.off") })}</p>
            )}
            <p>{t("scheduled.switch.hint")}</p>
            <p data-testid="scheduled-zone">{timing.zone}</p>
            {writable || project.archived ? null : <p>{t("scheduled.readOnly")}</p>}
          </div>
        ) : null}
        {proposals.length > 0 ? (
          <section aria-label={t("scheduled.proposals.title")} data-testid="scheduled-proposals">
            <div className="phone-group-head"><h2>{t("scheduled.proposals.title")}</h2></div>
            <p className="phone-hint">{t("scheduled.proposals.hint")}</p>
            <ul className="phone-list">
              {proposals.map((p) => (
                <li key={p.id} className="phone-row" data-testid="scheduled-proposal" data-task={p.id}>
                  <div className="row-stack">
                    <span className="row-stack-title">{p.name}</span>
                    <span className="row-stack-meta">{[p.proposedBy ? t("scheduled.proposal.by", { name: nameOf(p.proposedBy) }) : "", p.scheduleText].filter(Boolean).join(" · ")}</span>
                  </div>
                  <Button size="sm" aria-haspopup="dialog" aria-label={t("scheduled.phone.review", { name: p.name })} onClick={(e) => openProposal(e, p.id)}>{t("scheduled.phone.review.button")}</Button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
        {list.data && tasks.length === 0 ? (
          <div className="empty phone-empty-block"><h2 className="empty-title">{t("scheduled.empty.title")}</h2><p className="empty-text">{t("scheduled.empty.text")}</p></div>
        ) : null}
        {tasks.length > 0 ? (
          <ul className="phone-list" aria-label={t("scheduled.page")}>
            {tasks.map((x) => <TaskRow key={x.id} task={x} slug={slug} canWrite={writable} meta={metaOf(x)} onConflict={onConflict} onMore={onMore} />)}
          </ul>
        ) : null}
        {list.data && writable ? (
          <section aria-label={t("scheduled.templates.title")} data-testid="scheduled-templates">
            <div className="phone-group-head"><h2>{t("scheduled.templates.title")}</h2></div>
            <ul className="phone-list">
              {TEMPLATES.map((tpl) => (
                <li key={tpl.id} className="phone-row">
                  <div className="row-stack"><span className="row-stack-title">{t(TEMPLATE_NAME[tpl.id])}</span></div>
                  <Button size="sm" to={`/p/${slug}/scheduled/new?template=${tpl.id}`} data-testid={`scheduled-template-${tpl.id}`}>{t("scheduled.templates.use")}</Button>
                </li>
              ))}
            </ul>
          </section>
        ) : null}
      </div>
      {rowSheet && writable && sheet?.kind === "row" ? (
        <RowSheet title={rowSheet.name} opener={opener} onClose={close} asking={sheet.asking} ask={t("scheduled.delete.ask", { name: rowSheet.name })}
          choices={[{ value: "history", label: t("scheduled.card.history") }, { value: "edit", label: t("scheduled.edit") }, { value: "delete", label: t("scheduled.delete"), danger: true }]}
          onPick={(v) => (v === "delete" ? ask(rowSheet.id) : void navigate(`/p/${slug}/scheduled/${rowSheet.id}${v === "edit" ? "/edit" : ""}`))}
          testId="scheduled-delete-confirm" words={{ confirm: t("scheduled.delete.confirm"), cancel: t("scheduled.delete.cancel"), deleted: t("scheduled.deleted") }}
          del={del} target={{ id: rowSheet.id, version: rowSheet.version }} fail={fail} />
      ) : null}
      {proposalSheet ? (
        <ProposalSheet title={t("scheduled.phone.proposal", { name: proposalSheet.name })} opener={opener} onClose={close} writable={writable} target={{ id: proposalSheet.id, version: proposalSheet.version }}
          testIds={{ open: "scheduled-proposal-open", decline: "scheduled-proposal-decline" }} words={{ open: t("scheduled.proposal.open"), decline: t("scheduled.proposal.decline"), declined: t("scheduled.proposal.declined") }}
          open={open} decline={decline} opened={(r) => navigate(`/p/${slug}/scheduled/${r.task.id}/edit`)} fail={fail}>
          <p className="phone-sheet-text">{proposalSheet.proposedBy ? t("scheduled.proposal.by", { name: nameOf(proposalSheet.proposedBy) }) : ""}</p>
          {proposalSheet.reason ? <p className="phone-sheet-text" data-testid="scheduled-proposal-reason">{t("scheduled.proposal.reason", { reason: proposalSheet.reason })}</p> : null}
          <p className="phone-sheet-text">{proposalSheet.scheduleText}</p>
          {proposalSheet.agentRemoved ? <p className="phone-sheet-text">{removedText(t, proposalSheet)}</p> : null}
        </ProposalSheet>
      ) : null}
    </main>
  );
}
