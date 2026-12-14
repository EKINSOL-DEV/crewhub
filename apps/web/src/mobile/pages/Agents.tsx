/* Agents on a phone (CL-474 slice 8b): the read-only list as flat rows (`program · model · external · last seen`), "Other work sessions" under it as on the desktop. A tap on an
   agent opens its sheet: the way to its own page (the desktop page: cards in one column) and every project link the desktop row has. The app bar's + makes an external bot
   (the same dialog). The leads the probe does not see keep their notice with the command that starts them. Same inventory query as the desktop list. */
import { useCallback, useMemo, useState } from "react";
import type { AgentDetailOut, AgentLane } from "../../api/types";
import { Avatar } from "../../components/Avatar";
import { Icon } from "../../components/Icon";
import { agentPath, Projects, projectsOf, useFactLabels, type Inventory } from "../../components/agents/AgentFacts";
import { ExternalBotDialog } from "../../components/agents/ExternalBot";
import { isLead, NotRunningLeads, runsInHerdr, useRunningAgents } from "../../components/agents/LeadStart";
import { Button } from "../../components/primitives";
import { useT } from "../../i18n";
import { CardSheet } from "../CardSheet";
import { useAppBar } from "../appbar";
import "../phone.css";
import "./settings-phone.css";
import { formatAgo } from "../../lib/time";

export function AgentsPhone({ data }: { data: Inventory }) {
  const { t } = useT();
  const label = useFactLabels(data);
  const [making, setMaking] = useState(false);
  /* the sheet keeps only WHICH agent (and what opened it) and reads it from the live inventory */
  const [open, setOpen] = useState<{ id: string; opener: HTMLElement } | null>(null);
  const make = useCallback(() => setMaking(true), []);
  const title = t("users.agents");
  const action = useMemo(() => <Button variant="primary" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={t("agents.external.new")} onClick={make} />, [t, make]);
  useAppBar({ title, action });
  const running = useRunningAgents();
  const gone = data.agents.filter((a) => isLead(a) && runsInHerdr(a, running) === false);
  const current = open ? data.agents.find((a) => a.id === open.id) : undefined;
  if (open && !current) setOpen(null);
  const agentIds = new Set(data.agents.map((a) => a.id));
  const others = data.lanes.filter((lane) => !lane.agentId || !agentIds.has(lane.agentId)); // lanes with no agent in the list, as on the desktop
  const rows = data.agents.flatMap((agent) => {
    const lanes = data.lanes.filter((l) => l.agentId === agent.id);
    return (lanes.length ? lanes : [null]).map((lane) => ({ agent, lane }));
  });
  const meta = (agent: AgentDetailOut, lane: AgentLane | null) => [
    lane?.kind,
    lane ? label.model(lane.desired.model) : null,
    agent.external ? t("agents.external.chip") : null,
    agent.lastSeenAt ? t("agents.phone.lastSeen", { when: formatAgo(t, agent.lastSeenAt, { sentence: true }) }) : t("agents.phone.lastSeenNever"),
  ].filter(Boolean).join(" · ");
  return (
    <div className="phone-page" data-testid="agents-inventory">
      <NotRunningLeads leads={gone} />
      {rows.length === 0 ? <p className="phone-empty">{t("users.empty")}</p> : null}
      <ul className="phone-list">
        {rows.map(({ agent, lane }) => (
          <li key={`${agent.id}:${lane?.id ?? "none"}`} data-lane-id={lane?.id}>
            <button type="button" className="row-stack" aria-haspopup="dialog" onClick={(e) => setOpen({ id: agent.id, opener: e.currentTarget })}>
              <span className="lead"><Avatar kind="agent" name={agent.displayName} /></span>
              <span className="row-stack-title">{agent.displayName}</span>
              <span className="row-stack-meta">{meta(agent, lane)}</span>
              <span className="trail"><Icon name="chevron-right" /></span>
            </button>
          </li>
        ))}
      </ul>
      {others.length ? (
        <section aria-labelledby="other-lanes-title">
          <div className="phone-section-head"><h2 id="other-lanes-title">{t("agents.inventory.otherLanes")}</h2></div>
          <ul className="phone-list">
            {others.map((lane) => (
              <li key={lane.id}>
                <div className="row-stack">
                  <span className="row-stack-title cell-mono">{lane.name}</span>
                  <span className="row-stack-meta">{[lane.kind, label.model(lane.desired.model)].join(" · ")}</span>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {open && current ? (
        <CardSheet title={current.displayName} onClose={() => setOpen(null)} opener={open.opener}>
          <div className="settings-sheet">
            <div><Button to={agentPath(current.id)}>{t("mobile.agents.open")}</Button></div>
            {projectsOf(current).lead.length + projectsOf(current).member.length ? (
              <>
                <h3 className="team-sheet-h">{t("agents.inventory.colProjects")}</h3>
                <p className="agent-pills"><Projects agent={current} /></p>
              </>
            ) : null}
          </div>
        </CardSheet>
      ) : null}
      {making ? <ExternalBotDialog onClose={() => setMaking(false)} /> : null}
    </div>
  );
}
