/* The small facts of an agent lane, shared by the list rows and the agent page: pills, location, status, projects. */
import type { ReactNode } from "react";
import type { AgentDetailOut, AgentLane, LaneDriftField } from "../../api/types";
import type { readAgentsInventory } from "../../api/agents";
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import { Icon } from "../Icon";
import { shortModel } from "./model";

export type Inventory = Extract<Awaited<ReturnType<typeof readAgentsInventory>>, { mode: "inventory" }>;

export const agentPath = (name: string) => `/settings/agents/${encodeURIComponent(name)}`;

const EFFORT_KEYS = { low: "agents.pill.effort.low", medium: "agents.pill.effort.medium", high: "agents.pill.effort.high" } as const;

export function useFactLabels(data: Inventory) {
  const { t } = useT();
  return {
    model: (model: string | null | undefined) => shortModel(model) ?? t("agents.inventory.unknown"),
    effort: (effort: string | null | undefined) => (effort === "low" || effort === "medium" || effort === "high" ? t(EFFORT_KEYS[effort]) : null),
    account: (id: number | null | undefined) => (id == null ? null : data.accounts.find((a) => a.id === id)?.label ?? t("agents.inventory.accountNumber", { id })),
  };
}

/** The configured model, effort and account as three chips (the account only where the lane has one). */
export function ModelPills({ lane, data }: { lane: AgentLane | null; data: Inventory }) {
  const { t } = useT();
  const label = useFactLabels(data);
  if (!lane) return null;
  const effort = label.effort(lane.desired.effort);
  const account = lane.kind === "claude" ? label.account(lane.desired.account) : null;
  return <>
    <Chip className="agent-pill-model" data-unknown={!lane.desired.model ? "" : undefined} title={t("agents.pill.model", { value: lane.desired.model ?? t("agents.inventory.unknown") })}>{label.model(lane.desired.model)}</Chip>
    {effort ? <Chip title={t("agents.pill.effortTitle", { value: effort })}>{effort}</Chip> : null}
    {account ? <Chip title={t("agents.pill.accountTitle", { value: account })}>{account}</Chip> : null}
  </>;
}

/** "acme · w17:p1": where the lane lives. */
export function Location({ lane, session }: { lane: AgentLane | null; session?: string }) {
  const text = lane ? [lane.session, lane.pane].filter(Boolean).join(" · ") : session;
  return text ? <span className="agent-where">{text}</span> : null;
}

export const isUnobserved = (lane: AgentLane) => {
  const o = lane.observed;
  return !o || [o.kind, o.model, o.effort, o.account, o.permissionMode].every((value) => value == null);
};

export const DRIFT_KEYS: Record<LaneDriftField, string> = {
  kind: "agents.inventory.drift.kind", model: "agents.inventory.drift.model", effort: "agents.inventory.drift.effort",
  account: "agents.inventory.drift.account", permissionMode: "agents.inventory.drift.permissionMode",
};

/** The i18n key of an agent's role: the builders' shared read-only key (CL-120) is a probe in the database, but it is not a lane
 *  and not a probe of ours: it says what it is, so nobody mistakes it for one. */
/* An external bot (CL-314) is stored with the role lead (the stored role does not change) but it can never be a project's lead: it reads "External bot". */
export const agentRoleKey = (agent: Pick<AgentDetailOut, "role" | "isBuilderReader"> & { external?: boolean; reader?: boolean; viewer?: boolean }) =>
  agent.viewer ? "agents.viewer.role" : agent.reader ? "agents.reader.role" : agent.external ? "agents.external.role" : agent.isBuilderReader ? "role.builderReadOnly" : `role.${agent.role}`;

/** What the row needs to say about the lane and only when it matters: lifecycle, disabled, not observed, drift. */
export function StatusChips({ lane, agent }: { lane: AgentLane | null; agent?: AgentDetailOut }) {
  const { t } = useT();
  const chips: ReactNode[] = [];
  const add = (key: string, text: string, warn?: boolean) => chips.push(<Chip key={key} tone={warn ? "warn" : undefined} icon={warn ? <Icon name="alert" size="sm" /> : undefined}>{text}</Chip>);
  if (!lane && agent?.viewer) add("viewer", t("agents.viewer.chip"));
  else if (!lane && agent?.reader) add("reader", t("agents.reader.chip"));
  else if (!lane && agent?.external) add("external", t("agents.external.chip"));
  else if (!lane) add(agent?.isBuilderReader ? "builder-read" : "no-lane", t(agent?.isBuilderReader ? "role.builderReadOnly" : "agents.inventory.noLane"));
  else if (lane.restarting) add("restarting", t("agents.inventory.restarting"));
  else if (lane.lifecycle === "closed") add("closed", t("agents.inventory.closed"));
  else if (isUnobserved(lane)) add("unobserved", t("agents.row.notObserved"));
  else if (lane.drift?.length) add("drift", lane.drift.includes("model") ? t("agents.row.observed", { model: shortModel(lane.observed?.model) ?? t("agents.inventory.unknown") }) : t("agents.inventory.driftDetails", { fields: lane.drift.map((f) => t(DRIFT_KEYS[f])).join(", ") }), true);
  if (agent?.needsLoginSince) add("needs-login", t("agents.needsLogin"), true);
  if (agent?.external && agent.notPickedUp > 0) add("not-picked-up", t("agents.external.notPickedUp", { count: agent.notPickedUp }));
  if (agent?.disabled) add("disabled", t("agents.controls.isOff"));
  return <>{chips}</>;
}

/** The projects an agent leads and belongs to. The server always sends them; an answer without them (an older server, a partial one) reads as none:
 *  the page shows the agent, it never throws (a render error replaces the whole page with the router's error screen). */
export const projectsOf = (agent: Pick<AgentDetailOut, "projects">) => ({ lead: agent.projects?.lead ?? [], member: agent.projects?.member ?? [], memberArchived: agent.projects?.memberArchived ?? [] });

export function Projects({ agent, compact }: { agent: AgentDetailOut; compact?: boolean }) {
  const { t } = useT();
  const own = projectsOf(agent);
  const leads = new Set(own.lead.map((p) => p.slug));
  const projects = [...own.lead, ...own.member.filter((p) => !leads.has(p.slug))];
  const role = (slug: string) => t(leads.has(slug) ? "agents.inventory.projectLead" : "agents.inventory.projectMember");
  // Compact (the list): the key alone, the role in the tooltip and the accessible name.
  return <>{projects.map((p) => compact
    ? <Chip.Link key={p.slug} type="project" to={`/p/${p.slug}`} linkKey={p.key} hint={role(p.slug)} aria-label={`${p.key}, ${role(p.slug)}`} />
    : <Chip.Link key={p.slug} type="project" to={`/p/${p.slug}`} linkKey={p.key} title={role(p.slug)} />)}</>;
}

