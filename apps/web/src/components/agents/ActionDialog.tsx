import { addAgentToProjectWrite, patchAgentWrite, removeAgentFromProjectWrite } from "../../api/agents";
import { useId, useState, type ReactNode } from "react";
import { useAgentWrite } from "../../api/agents";
import { accessStays } from "../../api/client";
import { useProjects } from "../../api/projects";
import type { AgentDetailOut, AgentPatchedResponse } from "../../api/types";
import { Link } from "react-router-dom";
import { agentPath, projectsOf } from "./AgentFacts";
import { Rights } from "./Rights";
import { Keys } from "./Keys";
import { NewKeyDialog } from "./ExternalBot";
import { useT } from "../../i18n";
import { Button, Card, Field, useCardDialog } from "../primitives";

/** Composition of the existing card-dialog variant; no new primitive. */
export function AgentDialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  const { t } = useT();
  const id = useId();
  const dialog = useCardDialog({ onClose });
  return <dialog {...dialog} className="card-dialog agent-control-dialog" aria-labelledby={id}><Card><Card.Header title={title} titleId={id} action={<Button onClick={onClose}>{t("agents.controls.close")}</Button>} /><Card.Body>{children}</Card.Body></Card></dialog>;
}

export function ControlError({ error }: { error: unknown }) {
  const { t } = useT();
  return error ? <p role="alert">{accessStays(error) ?? t("agents.controls.error")}</p> : null;
}

export function AgentProjectsDialog({ agent, onClose }: { agent: AgentDetailOut; onClose: () => void }) {
  const { t } = useT();
  const projects = useProjects();
  const [changed, setChanged] = useState<Record<string, boolean>>({});
  const control = useAgentWrite();
  return <AgentDialog title={t("agents.controls.projects")} onClose={onClose}>
    {(projects.data?.projects ?? []).map((project) => {
      const member = changed[project.slug] ?? projectsOf(agent).member.some((p) => p.slug === project.slug);
      return <Field key={project.id} control="checkbox" label={project.name} checked={member} disabled={control.isPending} onChange={() => control.mutate(member ? removeAgentFromProjectWrite(agent.id, project.slug) : addAgentToProjectWrite(agent.id, project.slug), { onSuccess: () => setChanged({ ...changed, [project.slug]: !member }) })} />;
    })}
    {projectsOf(agent).memberArchived.map((p) => { // it can only be ended here: a new membership of an archived project is refused
      const member = changed[p.slug] ?? true;
      return <Field key={p.slug} control="checkbox" label={p.key} hint={t("agents.members.archivedHint")} checked={member} disabled={control.isPending || !member} onChange={() => control.mutate(removeAgentFromProjectWrite(agent.id, p.slug), { onSuccess: () => setChanged({ ...changed, [p.slug]: false }) })} />;
    })}<ControlError error={projects.error || control.error} />
  </AgentDialog>;
}

/** A request that would have taken something away ended with this switch: what is still there, and the page where it can be taken away by hand. */
function StillThere({ kept }: { kept: AgentPatchedResponse["stillThere"] }) {
  const { t } = useT();
  if (!kept.length) return null;
  return <div role="alert"><p>{t("agents.controls.stillThere")}</p>
    <ul>{kept.map((k, i) => <li key={i}>{t(k.kind === "right" ? "agents.controls.stillRight" : k.archived ? "agents.controls.stillArchived" : "agents.controls.stillMember", { name: k.agent, scope: k.project ?? t("agents.controls.allProjects") })} <Link to={agentPath(k.agent)}>{t("agents.controls.stillOpen", { name: k.agent })}</Link></li>)}</ul>
  </div>;
}

export function DisableDialog({ agent, onClose }: { agent: AgentDetailOut; onClose: () => void }) {
  const { t } = useT();
  const control = useAgentWrite<AgentPatchedResponse>();
  // An admin confirms this target and intent (any admin may disable, only the owner enables); refetches cannot reinterpret a retry.
  const [bound] = useState(() => ({ id: agent.id, name: agent.displayName, revision: agent.revision, disabled: !agent.disabled }));
  return <AgentDialog title={t(bound.disabled ? "agents.controls.off" : "agents.controls.on")} onClose={onClose}><p>{t(bound.disabled ? "agents.controls.switchOff" : "agents.controls.switchOn", { name: bound.name })}</p><ControlError error={control.error} />
    <Button disabled={control.isPending || control.isSuccess || bound.revision == null} onClick={() => control.mutate(patchAgentWrite(bound.id, { revision: bound.revision, disabled: bound.disabled }))}>{t("agents.controls.confirm")}</Button>{control.isSuccess ? <><p role="status">{t("agents.controls.updated")}</p><StillThere kept={control.data.stillThere} /></> : null}
  </AgentDialog>;
}

/** What the agent page has open: one of the dialogs of the agent's own administration (rights, projects, keys, disable). */
export type OpenDialog = { kind: "rights" | "projects" | "keys" | "disable" | "newkey" };

export function AgentDialogs({ dialog, agent, onClose }: { dialog: OpenDialog | null; agent?: AgentDetailOut; onClose: () => void }) {
  if (!dialog || !agent) return null;
  switch (dialog.kind) {
    case "rights": return <Rights agent={agent} onClose={onClose} />;
    case "projects": return <AgentProjectsDialog agent={agent} onClose={onClose} />;
    case "keys": return <Keys agent={agent} onClose={onClose} />;
    case "disable": return <DisableDialog agent={agent} onClose={onClose} />;
    case "newkey": return <NewKeyDialog agent={agent} onClose={onClose} />;
  }
}
