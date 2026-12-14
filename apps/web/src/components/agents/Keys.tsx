import { useState } from "react";
import { revokeAgentKeyWrite, useAgentWrite } from "../../api/agents";
import type { AgentDetailOut } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Chip } from "../primitives";
import { AgentDialog, ControlError } from "./ActionDialog";

export function Keys({ agent, onClose }: { agent: AgentDetailOut; onClose: () => void }) {
  const { t } = useT();
  const control = useAgentWrite();
  const [selected, setSelected] = useState<string | null>(null);
  const [revoked, setRevoked] = useState<string[]>([]);
  return <AgentDialog title={t("agents.colKeys")} onClose={onClose}>
    {agent.keys === null ? <p>{t("agents.controls.filtered")}</p> : !agent.keys.length ? <p>{t("agents.noKeys")}</p> : <ul>{agent.keys.map((key) => <li key={key.fingerprint}>
      <span className="cell-mono">{key.fingerprint}</span> {key.scope ? <Chip tone={key.scope === "admin" ? "warn" : undefined} data-scope={key.scope}>{t(key.scope === "admin" ? "agents.controls.keyAdmin" : "agents.controls.keyAgent")}</Chip> : null}
      {key.revokedAt || revoked.includes(key.fingerprint) ? <Chip>{t("agents.revoked")}</Chip> : selected === key.fingerprint ? <><p>{t("agents.revokeConfirm", { fingerprint: key.fingerprint })}</p><Button disabled={control.isPending} onClick={() => control.mutate(revokeAgentKeyWrite(agent.id, key.fingerprint), { onSuccess: () => { setSelected(null); setRevoked([...revoked, key.fingerprint]); } })}>{t("agents.controls.confirm")}</Button></> : <Button disabled={control.isPending} onClick={() => setSelected(key.fingerprint)}>{t("agents.revoke")}</Button>}
    </li>)}</ul>}<ControlError error={control.error} />
  </AgentDialog>;
}
