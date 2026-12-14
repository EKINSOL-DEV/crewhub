/* Settings → Agents (CL-233, CLI first): a READ-ONLY list. Nothing here starts, stops or changes an agent: that is done on the machine with the
   `crewhub` command, by a lead for its team or by the owner. The page says who is there and, for a lead the probe does not see, which command starts it. */
import { Link } from "react-router-dom";
import type { AgentDetailOut, AgentLane, LaneOut } from "../../api/types";
import { useT } from "../../i18n";
import { useState } from "react";
import { Button, Card, Chip } from "../primitives";
import { ConnectWorldCard } from "./ConnectWorld";
import { ExternalBotDialog } from "./ExternalBot";
import { agentPath, ModelPills, Projects, projectsOf, type Inventory } from "./AgentFacts";
import { isLead, NotRunningLeads, runsInHerdr, useRunningAgents } from "./LeadStart";
import "./agents.css";
import { Time } from "../Time";

/* One quiet header row names the columns, so the cells need no labels (hidden below 900px, where the rows stack). */
function ListHead() {
  const { t } = useT();
  return <div className="agent-head" aria-hidden="true">{["users.colName", "agents.head.model", "agents.inventory.colProjects", "agents.head.lead", "users.colLastSeen"].map((key) => <span key={key}>{t(key)}</span>)}</div>;
}

/** The leads of the projects an agent belongs to (not itself), by display name. */
function leadsOf(agent: AgentDetailOut, data: Inventory): string[] {
  const own = projectsOf(agent);
  const slugs = new Set([...own.lead, ...own.member].map((p) => p.slug));
  return data.agents.filter((a) => a.id !== agent.id && projectsOf(a).lead.some((p) => slugs.has(p.slug))).map((a) => a.displayName);
}

function Program({ lane }: { lane: AgentLane | LaneOut | null }) {
  return lane ? <Chip className="agent-pill-kind" data-testid="agent-kind">{lane.kind}</Chip> : null;
}

function AgentRow({ agent, lane, data }: { agent: AgentDetailOut; lane: AgentLane | null; data: Inventory }) {
  const { t } = useT();
  const leads = leadsOf(agent, data);
  return <li className="agent-row" data-lane-id={lane?.id}>
    <Link className="agent-row-name" to={agentPath(agent.id)}><Chip.Person person={{ kind: "agent", displayName: agent.displayName }} /></Link>
    <div className="agent-row-pills"><Program lane={lane} /><ModelPills lane={lane} data={data} />
      {agent.external ? <Chip data-testid="external-chip">{t("agents.external.chip")}</Chip> : null}
      {agent.external && agent.notPickedUp > 0 ? <Chip data-testid="not-picked-up">{t("agents.external.notPickedUp", { count: agent.notPickedUp })}</Chip> : null}</div>
    <div className="agent-row-projects"><Projects agent={agent} compact /></div>
    <div className="agent-row-lead"><span className="agent-row-label">{t("agents.head.lead")}</span>{leads.length ? leads.join(", ") : <span className="subtle">{t("agents.head.noLead")}</span>}</div>
    <div className="agent-row-seen"><span className="agent-row-label">{t("users.colLastSeen")}</span>{agent.lastSeenAt ? <Time iso={agent.lastSeenAt} /> : <span className="subtle">{t("common.never")}</span>}</div>
  </li>;
}

export function AgentsInventory({ data }: { data: Inventory }) {
  const { t } = useT();
  const [making, setMaking] = useState(false);
  const running = useRunningAgents();
  const gone = data.agents.filter((a) => isLead(a) && runsInHerdr(a, running) === false);
  const agentIds = new Set(data.agents.map((a) => a.id));
  // Each linked lane gets a row, closed ones too; a principal without a lane still has one.
  const rows = data.agents.flatMap((agent) => {
    const lanes = data.lanes.filter((l) => l.agentId === agent.id);
    return (lanes.length ? lanes : [null]).map((lane) => ({ agent, lane }));
  });
  const others = data.lanes.filter((lane) => !lane.agentId || !agentIds.has(lane.agentId));
  return <>
    <div className="agents-inventory" data-testid="agents-inventory">
      <Card variant="notice" data-testid="agents-ask-lead">
        <Card.Body><p className="notice-text"><span className="notice-title">{t("agents.ask.title")}</span><span className="notice-hint">{t("agents.ask.text")}</span></p></Card.Body>
      </Card>
      <NotRunningLeads leads={gone} />
      <Card as="section" aria-labelledby="agents-title">
        <Card.Header title={t("users.agents")} titleId="agents-title" action={<Button size="sm" onClick={() => setMaking(true)}>{t("agents.external.new")}</Button>} />
        {rows.length ? <><ListHead /><ul className="agent-list">{rows.map(({ agent, lane }) => <AgentRow key={`${agent.id}:${lane?.id ?? "none"}`} agent={agent} lane={lane} data={data} />)}</ul></> : <Card.Body>{t("users.empty")}</Card.Body>}
      </Card>
      <ConnectWorldCard data={data} />
      {others.length ? <Card as="section" aria-labelledby="other-lanes-title">
        <Card.Header title={t("agents.inventory.otherLanes")} titleId="other-lanes-title" />
        <ul className="agent-list">{others.map((lane) => <li className="agent-row" key={lane.id}>
          <span className="agent-row-name cell-mono">{lane.name}</span>
          <div className="agent-row-pills"><Program lane={lane} /><ModelPills lane={lane} data={data} /></div>
        </li>)}</ul>
      </Card> : null}
    </div>
    {making ? <ExternalBotDialog onClose={() => setMaking(false)} /> : null}
  </>;
}
