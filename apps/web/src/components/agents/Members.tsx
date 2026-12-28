/* CL-336: the agent's project memberships and its operator flag, on the agent's page (Settings > Agents > one agent). Memberships are Chips with a
   remove action and an add through a Menu of the projects it is not in yet; lead rows are shown, not editable here (the project's lead is changed in
   the project). The operator flag is the OWNER's switch ("may write in every project"); the server checks the owner and the agent's revision.
   Every change is audited by the server (membership.add / membership.remove / the flag's own entry); CL-337: the page shows the LAST change in one line (who, what, when).
   CL-491.2 PR-2h: the Protected flag is the owner's too, and shown ONLY to the owner (PUT /api/agents/{name}/protected); a click asks first, as the lane's
   permission mode does (a question with Yes and Cancel); the server checks the owner and the agent's revision again. */
import { useState } from "react";
import { accessStays } from "../../api/client";
import { addAgentToProjectWrite, removeAgentFromProjectWrite, setAgentOperatorWrite, setAgentProtectedWrite } from "../../api/agents";
import { useAgentChanges, useAgentWrite } from "../../api/agents";
import { useProjects } from "../../api/projects";
import type { AgentDetailOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { whoDid } from "../bubbles/whoAsks";
import { Icon } from "../Icon";
import { Button, Card, Chip, Field, Menu } from "../primitives";
import { projectsOf } from "./AgentFacts";
import { formatAgo } from "../../lib/time";

export function Members({ agent }: { agent: AgentDetailOut }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const control = useAgentWrite();
  const last = useAgentChanges(agent.id).data?.[0];
  const projects = useProjects();
  const own = projectsOf(agent);
  const lead = new Set(own.lead.map((p) => p.slug));
  const member = own.member.filter((p) => !lead.has(p.slug));
  const inAny = new Set([...own.lead, ...own.member].map((p) => p.slug));
  const addable = (projects.data?.projects ?? []).filter((p) => !p.archivedAt && !inAny.has(p.slug));
  const nowhere = own.lead.length + member.length + own.memberArchived.length === 0;
  const writes = !(agent.reader || agent.viewer || agent.isBuilderReader); // the others only read, in a project too
  const busy = control.isPending;
  const operator = agent.isOperator;
  const [asking, setAsking] = useState<{ value: boolean; revision: number } | null>(null); // the value and revision seen when the owner clicked
  return (
    <Card as="section" aria-labelledby="members-title" data-testid="agent-members">
      <Card.Header title={t("agents.members.title")} titleId="members-title" />
      <Card.Body className="stack">
        <div className="chip-row" data-testid="agent-member-chips">
          {own.lead.map((p) => <Chip key={`l-${p.slug}`} title={t("agents.inventory.projectLead")}><span>{p.key}</span><span className="chip-meta">{t("agents.inventory.projectLead")}</span></Chip>)}
          {member.map((p) => (
            <span className="cluster" key={`m-${p.slug}`}>
              <Chip><span>{p.key}</span><span className="chip-meta">{t("agents.inventory.projectMember")}</span></Chip>
              <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" size="sm" />} aria-label={t("agents.members.remove", { project: p.key })} disabled={busy} onClick={() => control.mutate(removeAgentFromProjectWrite(agent.id, p.slug))} />
            </span>
          ))}
          {own.memberArchived.map((p) => (
            <span className="cluster" key={`a-${p.slug}`} data-testid="agent-member-archived">
              <Chip><span>{p.key}</span><span className="chip-meta">{t("agents.members.archived")}</span></Chip>
              <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" size="sm" />} aria-label={t("agents.members.remove", { project: p.key })} disabled={busy} onClick={() => control.mutate(removeAgentFromProjectWrite(agent.id, p.slug))} />
            </span>
          ))}
          {nowhere ? <span className="subtle">{t("agents.inventory.noProjects")}</span> : null}
        </div>
        {nowhere && writes && !agent.isOperator ? <p className="hint">{t("agents.members.noneYet")}</p> : null}
        {own.memberArchived.length ? <p className="hint">{t("agents.members.archivedHint")}</p> : null}
        {isOwner && addable.length > 0 ? ( // adding a member grants access: the owner's (the server checks it too)
          <Menu
            name={t("agents.members.add")}
            trigger={{ label: t("agents.members.add"), icon: <Icon name="plus" size="sm" /> }}
            items={addable.map((p) => ({ label: `${p.key} · ${p.name}`, onSelect: () => control.mutate(addAgentToProjectWrite(agent.id, p.slug, {})) }))}
          />
        ) : null}
        {isOwner ? (
          <>
            <Field control="checkbox" label={t("agents.members.operator")} checked={operator} disabled={busy || agent.revision == null || agent.external}
              hint={t("agents.members.operatorHint")} data-testid="operator-switch"
              onChange={() => { if (agent.revision != null) control.mutate(setAgentOperatorWrite(agent.id, { value: !operator, revision: agent.revision })); }} />
            <Field control="checkbox" label={t("agents.members.protected")} checked={agent.protected}
              disabled={busy || asking != null || agent.revision == null || (!agent.protected && (agent.external || agent.disabled))}
              hint={t("agents.members.protectedHint")} data-testid="protected-switch"
              onChange={() => { if (agent.revision != null) setAsking({ value: !agent.protected, revision: agent.revision }); }} />
            {asking ? (
              <div data-testid="protected-confirm">
                <p>{t(asking.value ? "agents.members.protectedConfirmOn" : "agents.members.protectedConfirmOff", { name: agent.displayName })}</p>
                <div className="notice-actions">
                  <Button variant="primary" size="sm" onClick={() => { control.mutate(setAgentProtectedWrite(agent.id, asking)); setAsking(null); }}>{t("agents.members.protectedYes")}</Button>
                  <Button size="sm" onClick={() => setAsking(null)}>{t("agents.members.protectedNo")}</Button>
                </div>
              </div>
            ) : null}
          </>
        ) : (
          <p className="hint" data-testid="operator-readonly">{t(operator ? "agents.members.operatorOn" : "agents.members.operatorOff")}</p>
        )}
        {last ? (
          <p className="hint" data-testid="agent-last-change">{t(`agents.members.last.${last.action}.${last.outcome}`, { who: whoDid(t, { id: last.actorId, kind: last.actorKind, displayName: last.actorName, now: last.actorNow }), project: last.project ?? "", when: formatAgo(t, last.at) })}</p>
        ) : null}
        {control.error ? <p role="alert">{accessStays(control.error) ?? t("agents.controls.error")}</p> : null}
      </Card.Body>
    </Card>
  );
}
