/* /settings/agents/:name (admin): one agent, read-only facts (CL-233: CLI first, nothing here starts, stops or changes the machine) and the
   agent's own administration that stays on the server: rights, projects, keys (with revoke), disable and enable. */
import { useState } from "react";
import { useParams } from "react-router-dom";
import { useAgentsInventory } from "../api/agents";
import type { AgentDetailOut, LaneOut } from "../api/types";
import { LaneAccount, LanePermission } from "../components/agents/LaneAccount";
import { LaneModel } from "../components/agents/LaneModel";
import { ExternalLimits } from "../components/agents/ExternalLimits";
import { Members } from "../components/agents/Members";
import { ReaderReads } from "../components/agents/ReaderReads";
import { AgentDialogs, type OpenDialog } from "../components/agents/ActionDialog";
import { agentRoleKey, DRIFT_KEYS, isUnobserved, Location, Projects, projectsOf, StatusChips, useFactLabels, type Inventory } from "../components/agents/AgentFacts";
import { isLead, LeadStartAgain } from "../components/agents/LeadStart";
import { shortModel } from "../components/agents/model";
import { Avatar } from "../components/Avatar";
import { Button, Card, Chip } from "../components/primitives";
import { PictureControl } from "../components/settings/PictureControl";
import AdminOnly from "../components/settings/AdminOnly";
import { Crumbs } from "../components/Crumbs";
import { agentCrumbs } from "../components/settings/settingsCrumbs";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import "../components/agents/agents.css";
import { Time } from "../components/Time";

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return <div className="agent-fact"><dt className="hint">{label}</dt><dd>{children}</dd></div>;
}

function ObservedFacts({ lane, data }: { lane: LaneOut; data: Inventory }) {
  const { t } = useT();
  const label = useFactLabels(data);
  const o = lane.observed;
  if (isUnobserved(lane) && !o?.source) return <span className="subtle">{t("agents.inventory.notObserved")}</span>;
  const values = [o?.kind, o?.model, o?.effort, o?.account, o?.permissionMode];
  const drift = lane.drift;
  const age = lane.observedAt ? Math.max(0, Math.floor((data.fetchedAt - Date.parse(lane.observedAt)) / 60_000)) : null;
  const effort = label.effort(o?.effort);
  const account = label.account(o?.account);
  const driftText = drift?.length ? t("agents.inventory.driftDetails", { fields: drift.map((f) => t(DRIFT_KEYS[f])).join(", ") }) : t(values.every((v) => v != null) ? "agents.inventory.matches" : "agents.inventory.notFullyObserved");
  return <div className="agent-observed">
    <div className="agent-pills">
      {o?.model ? <Chip className="agent-pill-model">{label.model(o.model)}</Chip> : null}
      {effort ? <Chip>{effort}</Chip> : null}
      {account ? <Chip>{account}</Chip> : null}
    </div>
    <span className="subtle">{t(o?.source === "probe" ? "agents.inventory.source.probe" : "agents.inventory.source.started")}
      {lane.observedAt && age != null && Number.isFinite(age) ? <> · <Time iso={lane.observedAt} kind="age" sentence /></> : null}</span>
    {drift != null ? <Chip tone={drift.length ? "warn" : undefined}>{driftText}</Chip> : null}
  </div>;
}

function LaneCard({ lane, data, agent }: { lane: LaneOut; data: Inventory; agent: AgentDetailOut | undefined }) {
  const { t } = useT();
  const label = useFactLabels(data);
  const effort = label.effort(lane.desired.effort);
  const account = lane.kind === "claude" ? label.account(lane.desired.account) : null;
  return <Card as="section" aria-labelledby={`lane-${lane.id}`} data-lane-id={lane.id}>
    <Card.Header title={t("agents.page.lane", { name: lane.name })} titleId={`lane-${lane.id}`} />
    <Card.Body>
      <dl className="agent-facts-list">
        <Fact label={t("agents.pill.modelLabel")}><span className="agent-pills">
          <Chip className="agent-pill-model" data-unknown={!lane.desired.model ? "" : undefined}>{shortModel(lane.desired.model) ?? t("agents.inventory.unknown")}</Chip>
          {effort ? <Chip>{effort}</Chip> : null}
          {account ? <Chip>{account}</Chip> : null}
          <LaneAccount lane={lane} data={data} agent={agent} />
          <LaneModel lane={lane} agent={agent} />
        </span></Fact>
        {lane.kind === "claude" ? <Fact label={t("agents.permission.label")}><span className="agent-pills"><LanePermission lane={lane} agent={agent} /></span></Fact> : null}
        <Fact label={t("agents.page.kind")}>{lane.kind}</Fact>
        <Fact label={t("users.colSession")}><Location lane={lane} /></Fact>
        <Fact label={t("agents.inventory.observed")}><ObservedFacts lane={lane} data={data} /></Fact>
      </dl>
    </Card.Body>
  </Card>;
}

function AgentCard({ agent, open }: { agent: AgentDetailOut; open: (d: OpenDialog) => void }) {
  const { t } = useT();
  return <Card as="section" aria-labelledby="agent-card-title">
    <Card.Header title={t("agents.page.agent")} titleId="agent-card-title" />
    <Card.Body>
      <dl className="agent-facts-list">
        <Fact label={t("users.colRole")}>{t(agentRoleKey(agent))}</Fact>
        {agent.isCrewhubLead ? <Fact label={t("agents.lead.role")}><Chip data-testid="lead-role-chip">{t("agents.lead.holds")}</Chip></Fact> : null}
        <Fact label={t("agents.inventory.colProjects")}><span className="agent-pills">{projectsOf(agent).lead.length + projectsOf(agent).member.length ? <Projects agent={agent} /> : <span className="subtle">{t("agents.inventory.noProjects")}</span>}</span></Fact>
        <Fact label={t("users.colLastSeen")}>{agent.lastSeenAt ? <Time iso={agent.lastSeenAt} /> : t("common.never")}</Fact>
        <Fact label={t("users.colStatus")}>{t(agent.disabled ? "agents.controls.isOff" : "users.active")}</Fact>
      </dl>
      <PictureControl kind="agent" name={agent.id} label={t("agents.picture")} imageUrl={agent.imageUrl} mark={<Avatar kind="agent" name={agent.displayName} size="lg" imageUrl={agent.imageUrl ?? null} />} />
      <div className="agent-actions">
        {agent.rights !== null ? <Button size="sm" onClick={() => open({ kind: "rights" })}>{t("agents.controls.rights")}</Button> : null}
        <Button size="sm" onClick={() => open({ kind: "projects" })}>{t("agents.controls.projects")}</Button>
        {agent.keys !== null ? <Button size="sm" onClick={() => open({ kind: "keys" })}>{t("agents.colKeys")}</Button> : null}
        {agent.external && agent.keys !== null ? <Button size="sm" onClick={() => open({ kind: "newkey" })}>{t("agents.external.newKey")}</Button> : null}
        {agent.revision != null ? <Button size="sm" variant={agent.disabled ? undefined : "danger"} onClick={() => open({ kind: "disable" })}>{t(agent.disabled ? "agents.controls.on" : "agents.controls.off")}</Button> : null}
      </div>
    </Card.Body>
  </Card>;
}

/** For a lead: the command that starts it again. Neutral (no claim): the page does not know whether it runs. */
function LeadHelp({ agent }: { agent: AgentDetailOut }) {
  const { t } = useT();
  return <Card as="section" aria-labelledby="lead-help-title" data-testid="lead-start">
    <Card.Header title={t("agents.lead.notRunning")} titleId="lead-help-title" />
    <Card.Body className="stack">
      <p className="hint">{t("agents.lead.notRunningText")}</p>
      <LeadStartAgain name={agent.id} variant="main" size="sm" withCommand />
    </Card.Body>
  </Card>;
}

export default function SettingsAgentPage() {
  const { t } = useT();
  const { name = "" } = useParams();
  const { isAdmin } = useSession();
  const inventory = useAgentsInventory(isAdmin);
  const [dialog, setDialog] = useState<OpenDialog | null>(null);
  const data = inventory.data?.mode === "inventory" ? inventory.data : null;
  // The URL key is the agent id. A display name only stands in when no id matches and exactly one agent has it.
  const byName = data?.agents.filter((a) => a.displayName === name) ?? [];
  const agent = data?.agents.find((a) => a.id === name) ?? (byName.length === 1 ? byName[0] : undefined);
  const ambiguous = !agent && byName.length > 1;
  const lanes = data && !ambiguous ? (agent ? data.lanes.filter((l) => l.agentId === agent.id) : data.lanes.filter((l) => l.name === name || l.id === name)) : [];
  lanes.sort((a, b) => Number(a.lifecycle === "closed") - Number(b.lifecycle === "closed"));
  const body = () => {
    if (inventory.isError) return <LoadError query={inventory} what={t("agents.inventory.loadError")} />;
    if (!data) return <p role="status">{t("common.loading")}</p>;
    if (!agent && !lanes.length) return <Card><Card.Body><p role="alert">{t("agents.page.notFound", { name })}</p></Card.Body></Card>;
    return <>
      <Crumbs items={agentCrumbs(t, agent?.displayName, name)} />
      <div className="agent-page-head">
        <h2 className="agent-page-title" tabIndex={-1}>{agent ? <Chip.Person person={{ kind: "agent", displayName: agent.displayName }} /> : <span className="cell-mono">{name}</span>}</h2>
        <StatusChips lane={lanes[0] ?? null} agent={agent} />
      </div>
      {lanes.map((lane) => <LaneCard key={lane.id} lane={lane} data={data} agent={agent} />)}
      {agent?.external ? <Card><Card.Body><span className="subtle">{t(agent.viewer ? "agents.viewer.noLaneText" : agent.reader ? "agents.reader.noLaneText" : "agents.external.noLaneText")}</span></Card.Body></Card> : null}
      {agent && !agent.external && !lanes.length ? <Card><Card.Body><span className="subtle">{t(agent.isBuilderReader ? "role.builderReadOnly" : "agents.inventory.noLane")}</span> <Location lane={null} session={agent.herdrSession} /></Card.Body></Card> : null}
      {agent ? <AgentCard agent={agent} open={setDialog} /> : null}
      {agent ? <Members agent={agent} /> : null}
      {agent && data ? <ExternalLimits agent={agent} agents={data.agents} /> : null}
      {agent?.reader || agent?.viewer ? <ReaderReads agentId={agent.id} /> : null}
      {agent && isLead(agent) ? <LeadHelp agent={agent} /> : null}
      <AgentDialogs dialog={dialog} agent={agent} onClose={() => setDialog(null)} />
    </>;
  };
  return <AdminOnly><section className="agent-page" data-testid="settings-agent" aria-label={t("agents.page.title", { name })}>{body()}</section></AdminOnly>;
}
