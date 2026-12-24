/* Project page, Lead and session card: the lead (an enabled lead agent), the effective route, the fallback session. A different lead
   shows what the change would meet first (`lead-impact`): only new work follows it, nothing that exists changes. Saved with `revision`. */
import { useState, type FormEvent } from "react";
import { useAgents, useAgentsInventory } from "../../../api/agents";
import { isLiveLead, type PatchProjectRequest, type ProjectOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { leadStartCommand, type Where } from "../../placement/placement";
import { isAnother, sessionOf, sessionProblem, SessionPicker, useRunningSessions, WherePicker, type SessionValue } from "../../placement/Pickers";
import { Button, Card, Field } from "../../primitives";
import { useToast } from "../../Toast";
import { isConflict } from "../../../api/errors";
import { useLeadImpact, usePatchProject } from "../../../api/projects";
import { routeSentence } from "./route";

function Impact({ impact, current }: { impact: ReturnType<typeof useLeadImpact>; current: string }) {
  const { t } = useT();
  if (impact.isPending) return <p className="project-route" role="status">{t("project.lead.impactLoading")}</p>;
  if (impact.isError) return <p className="project-route" role="alert">{t("project.loadError")}</p>;
  const d = impact.data;
  return (
    <Card variant="notice" data-testid="lead-impact">
      <Card.Body>
        <div>
          <p className="project-impact-text">{t("project.lead.impact")}</p>
          <ul className="project-impact-list">
        <li>{t("project.lead.impactDeliveries", { n: d.openDeliveriesToCurrentLead })} ({current})</li>
        <li>{t("project.lead.impactAssigned", { n: d.assignedToCurrentLead })}</li>
        <li>{t("project.lead.impactUnassigned", { n: d.unassignedOpenTickets })}</li>
        {d.releaseDraft ? <li>{t("project.lead.impactDraft")}</li> : null}
        <li>{d.effectiveSession.session ? t("project.lead.impactRoute", { session: d.effectiveSession.session }) : t("project.lead.impactRouteNone")}</li>
          </ul>
        </div>
      </Card.Body>
    </Card>
  );
}

function LeadForm({ project, readOnly }: { project: ProjectOut; readOnly: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const patch = usePatchProject(project.slug);
  const agents = useAgents().data?.agents ?? [];
  const leads = agents.filter((a) => isLiveLead(a));
  const [lead, setLead] = useState(project.lead.id);
  /* CL-286 C: the fallback session is picked from what the machine reports as running (a saved name that is not running stays listed); "Another name" is typed.
     The lane's place is only READ here: the where picker fills the command of the NEXT start, it writes no lane and starts nothing. */
  const sessions = useRunningSessions(!readOnly);
  const saved = project.herdrSession ?? "";
  const [picked, setPicked] = useState<SessionValue>({ pick: saved, name: saved });
  const session = sessionOf(picked, sessions);
  const lane = useAgentsInventory(!readOnly).data?.lanes.find((l) => l.agentId === project.lead.id && !l.closedAt) ?? null;
  const [where, setWhere] = useState<Where>(lane?.where ?? "split");
  const options = leads.some((a) => a.id === project.lead.id) ? leads : [{ id: project.lead.id, displayName: project.lead.displayName }, ...leads];
  const leadChanged = lead !== project.lead.id;
  const sessionChanged = session !== saved;
  const sessionInvalid = sessionProblem(picked, sessions) || (isAnother(picked, sessions) && session === "");
  const body: Omit<PatchProjectRequest, "revision"> = {
    ...(leadChanged ? { leadId: lead } : {}),
    ...(sessionChanged ? { herdrSession: session === "" ? null : session } : {}),
  };
  /* A different lead is saved only after its impact was shown: no blind change. */
  const impact = useLeadImpact(project.slug, lead, leadChanged);
  const blocked = readOnly || (!leadChanged && !sessionChanged) || sessionInvalid || patch.isPending || (leadChanged && !impact.isSuccess);

  function submit(e: FormEvent) {
    e.preventDefault();
    if (blocked) return;
    patch.mutate({ revision: project.revision, ...body }, {
      onSuccess: () => toast(t("project.saved", { name: project.name })),
      onError: (err) => (isConflict(err) ? toast(t("project.conflictTitle"), t("project.conflictText")) : toastError(err)),
    });
  }
  return (
    <Card.Body as="form" className="stack project-form" onSubmit={submit} aria-label={t("project.lead")}>
      {project.leadOff ? <p className="project-route" role="status" data-testid="lead-off">{t("project.lead.off", { name: project.lead.displayName })}</p> : null}
      <p className="project-route" data-testid="effective-route">{routeSentence(t, project.effectiveRoute)}</p>
      <div className="form-row">
        <Field control="select" label={t("project.lead.lead")} id="project-lead" value={lead} disabled={readOnly} onChange={(e) => setLead(e.target.value)}>
          {options.map((a) => (
            <option key={a.id} value={a.id}>{a.id === project.lead.id ? t("project.lead.current", { name: a.displayName }) : a.displayName}</option>
          ))}
        </Field>
        <SessionPicker id="project-session" label={t("project.lead.session")} hint={t("project.lead.sessionHint")} value={picked} onChange={setPicked} sessions={sessions} emptyLabel={t("project.lead.sessionNone")} disabled={readOnly} />
      </div>
      {!readOnly ? (
        <div className="wizard-group" data-testid="lead-where">
          <p className="hint" data-testid="lead-where-current">{lane ? t("placement.lane.current", { where: t(`placement.where.${lane.where}`) }) : t("placement.lane.none")}</p>
          <div className="form-row">
            <WherePicker id="project-where" label={t("placement.lane.next")} value={where} onChange={setWhere} hint={t("placement.lane.nextHint")} />
          </div>
          <Field control="code" id="project-where-command" label={t("placement.lane.command")} value={leadStartCommand(project.lead.id, where)} />
        </div>
      ) : null}
      {leadChanged ? <Impact impact={impact} current={project.lead.displayName} /> : null}
      <div>
        <Button variant="primary" type="submit" disabled={blocked}>{t("project.lead.save")}</Button>
      </div>
    </Card.Body>
  );
}

export function LeadSession({ project, readOnly }: { project: ProjectOut; readOnly: boolean }) {
  const { t } = useT();
  return (
    <Card as="section" aria-labelledby="lead-title" data-testid="project-lead">
      <Card.Header title={t("project.lead")} titleId="lead-title" />
      <LeadForm key={JSON.stringify([project.lead.id, project.herdrSession])} project={project} readOnly={readOnly} />
    </Card>
  );
}
