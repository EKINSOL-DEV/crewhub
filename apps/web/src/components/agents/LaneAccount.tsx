/* CL-330: what the lane page says about the lane's claude account besides its name (the facts come from `crewhub accounts check`, recorded by an operator): signed in or not and which other account is
   the SAME organisation, a FLAG when the account is gone, its folder is missing or it is signed out (never kept silently), and, for the owner on EVERY claude lane (the postman's and a builder's too, CL-569), the
   narrow change of the lane's account (`PUT /api/agents/<name>/lane/account`: nothing else of the lane). Primitives only (Chip, Menu). */
import { useState } from "react";
import { setLaneAccountWrite, setLanePermissionModeWrite, useAgentWrite } from "../../api/agents";
import { ApiError } from "../../api/client";
import type { AgentDetailOut, LaneOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { Button, Chip, Menu } from "../primitives";
import type { Inventory } from "./AgentFacts";

/** CL-954: a lane that somebody else changed since this page read it says so; any other refusal keeps the words of its own control. */
export const laneErrorKey = (error: unknown, refused: string): string => (error instanceof ApiError && error.code === "request_stale" ? "agents.lane.stale" : refused);

export type AccountProblem = "gone" | "folder_missing" | "signed_out" | null;

/** The problem of the lane's account, or null: pure (tested), from the accounts and their checks. */
export function accountProblem(lane: Pick<LaneOut, "kind" | "desired">, accounts: Inventory["accounts"]): AccountProblem {
  const wanted = lane.desired.account;
  if (lane.kind !== "claude" || wanted == null) return null;
  const found = accounts.find((a) => a.id === wanted);
  if (!found) return "gone";
  const state = found.check?.state;
  return state === "folder_missing" || state === "signed_out" ? state : null;
}

export function LaneAccount({ lane, data, agent }: { lane: LaneOut; data: Inventory; agent: AgentDetailOut | undefined }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const control = useAgentWrite();
  if (lane.kind !== "claude") return null;
  const wanted = lane.desired.account;
  const found = data.accounts.find((a) => a.id === wanted);
  const problem = accountProblem(lane, data.accounts);
  const same = (found?.check?.sameAs ?? []).map((id) => data.accounts.find((a) => a.id === id)?.label ?? t("agents.inventory.accountNumber", { id }));
  const canChange = isOwner && agent != null; // CL-569: the owner, on every claude lane (an operator's own rule is the server's)
  return (
    <>
      {same.length > 0 ? <Chip data-testid="account-same-org" title={t("agents.account.sameOrgTitle")}>{t("agents.account.sameOrg", { accounts: same.join(", ") })}</Chip> : null}
      {problem ? <Chip tone="warn" data-testid="account-problem" icon={<Icon name="alert" size="sm" />}>{t(`agents.account.problem.${problem}`)}</Chip> : null}
      {canChange && data.accounts.length > 1 ? (
        <Menu
          name={t("agents.account.change")}
          trigger={{ label: t("agents.account.change"), icon: <Icon name="key" size="sm" /> }}
          items={data.accounts.filter((a) => a.id !== wanted).map((a) => ({
            label: a.label,
            onSelect: () => control.mutate(setLaneAccountWrite(agent.id, { accountId: a.id, revision: lane.revision })),
          }))}
        />
      ) : null}
      {control.error ? <span role="alert" className="hint">{t(laneErrorKey(control.error, "agents.controls.error"))}</span> : null}
    </>
  );
}

const PERMISSION_MODES = ["default", "bypassPermissions"] as const;

/** CL-574: the lane's permission mode (`default` or `bypassPermissions`) and, for the owner only and on a claude lane, the narrow change of it (`PUT /api/agents/<name>/lane/permission-mode`: nothing else of the
   lane) behind a confirm. It is used from the lane's next start or restart; a running pane is never touched, and the page says so. Primitives only (Chip, Menu, Button). */
export function LanePermission({ lane, agent }: { lane: LaneOut; agent: AgentDetailOut | undefined }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const control = useAgentWrite();
  const [pending, setPending] = useState<{ mode: (typeof PERMISSION_MODES)[number]; revision: number } | null>(null); // CL-954: with the lane's revision when the question was asked
  if (lane.kind !== "claude") return null;
  const current = lane.desired.permissionMode;
  const known = (PERMISSION_MODES as readonly string[]).includes(current);
  const canChange = isOwner && agent != null;
  return (
    <>
      <Chip data-testid="permission-mode">{known ? t(`agents.permission.${current as (typeof PERMISSION_MODES)[number]}`) : current}</Chip>
      {canChange ? (
        <Menu
          name={t("agents.permission.change")}
          trigger={{ label: t("agents.permission.change"), icon: <Icon name="key" size="sm" /> }}
          items={PERMISSION_MODES.filter((m) => m !== current).map((m) => ({ label: t(`agents.permission.${m}`), onSelect: () => setPending({ mode: m, revision: lane.revision }) }))}
        />
      ) : null}
      {canChange && pending ? (
        <div data-testid="permission-confirm">
          <p>{t("agents.permission.confirm", { name: agent.id, mode: t(`agents.permission.${pending.mode}`) })}</p>
          <div className="notice-actions">
            <Button variant="primary" size="sm" onClick={() => { control.mutate(setLanePermissionModeWrite(agent.id, { permissionMode: pending.mode, revision: pending.revision })); setPending(null); }}>{t("agents.permission.confirmYes")}</Button>
            <Button size="sm" onClick={() => setPending(null)}>{t("agents.permission.confirmNo")}</Button>
          </div>
        </div>
      ) : null}
      {canChange ? <span className="hint" data-testid="permission-used">{t("agents.permission.used")}</span> : null}
      {control.error ? <span role="alert" className="hint">{t(laneErrorKey(control.error, "agents.controls.error"))}</span> : null}
    </>
  );
}
