import { useState } from "react";
import { grantAgentRightWrite, revokeAgentRightWrite, useAgentWrite } from "../../api/agents";
import { useProjects } from "../../api/projects";
import type { AgentDetailOut } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Field } from "../primitives";
import { AgentDialog, ControlError } from "./ActionDialog";

export function Rights({ agent, onClose }: { agent: AgentDetailOut; onClose: () => void }) {
  const { t } = useT();
  const projects = useProjects();
  const control = useAgentWrite();
  const [project, setProject] = useState("");
  const [revoke, setRevoke] = useState<string | null>(null);
  const [grant, setGrant] = useState(false);
  const [done, setDone] = useState(false);
  return <AgentDialog title={t("agents.controls.rights")} onClose={onClose}>
    <p>{t("agents.controls.rightsHelp")}</p>
    {agent.rights === null ? <p>{t("agents.controls.filtered")}</p> : <>
      <ul>{agent.rights.map((right) => <li key={right.id}>{t("agents.controls.projectAdmin")} · {right.project?.key ?? t("agents.controls.allProjects")}
        {revoke === right.id ? <Button disabled={control.isPending || done} onClick={() => control.mutate(revokeAgentRightWrite(right.id), { onSuccess: () => { setRevoke(null); setDone(true); } })}>{t("agents.controls.confirm")}</Button> : <Button disabled={control.isPending || grant || done} onClick={() => setRevoke(right.id)}>{t("agents.revoke")}</Button>}
      </li>)}</ul>
      <Field control="select" label={t("agents.controls.scope")} value={project} disabled={control.isPending || grant || done} onChange={(e) => setProject(e.target.value)}><option value="">{t("agents.controls.allProjects")}</option>{(projects.data?.projects ?? []).map((p) => <option value={p.id} key={p.id}>{p.name}</option>)}</Field>
      {grant ? <><p>{t("agents.controls.grantConfirm", { name: agent.displayName, scope: projects.data?.projects.find((p) => p.id === project)?.name ?? t("agents.controls.allProjects") })}</p><Button disabled={control.isPending || done} onClick={() => control.mutate(grantAgentRightWrite({ agentId: agent.id, projectId: project || null, right: "project_admin" }), { onSuccess: () => { setGrant(false); setDone(true); } })}>{t("agents.controls.confirm")}</Button></> : <Button disabled={control.isPending || !!revoke || done || !projects.data} onClick={() => setGrant(true)}>{t("agents.controls.grant")}</Button>}
    </>}
    <ControlError error={projects.error || control.error} />{done ? <p role="status">{t("agents.controls.updated")}</p> : null}
  </AgentDialog>;
}
