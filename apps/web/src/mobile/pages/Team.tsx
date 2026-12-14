/* Team on a phone (CL-474 slice 7): the status counts as one row of chips on top (a tap filters; the choice is in the URL, `?state=`), then each work session
   under its own heading with its agents as flat rows (no lanes, no indent): name, what the terminal last reported, the state chip at the right edge. A tap on an agent
   opens a card-sheet: its state, its last report, the tickets it works on and Message. The same query and the same live updates as the desktop page (components/team). */
import { useAgentSummary } from "../../api/agents";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { TeamAgent, TeamSession } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { Avatar } from "../../components/Avatar";
import { openChat } from "../../components/bubbles/queries";
import { chatCanOpen, liveLeadOf, useBubblesData, useBubblesFeature } from "../../api/dm";
import { Chip } from "../../components/primitives";
import { Button } from "../../components/primitives";
import { AgentStatusChip } from "../../components/team/AgentStatusChip";
import { BlockedNote, SNAPSHOT_FRESH_MS, useBlockedSentence } from "../../components/team/blocked";
import { AGENT_STATUSES, agentStatus, countByStatus, groupLanes, type AgentStatus } from "../../components/team/lanes";
import { PostmanRow } from "../../components/team/PostmanRow";
import { useTeam } from "../../api/team";
import { UnsentInputChip } from "../../components/team/UnsentInputChip";
import { useSession } from "../../state/session";
import { useT } from "../../i18n";
import { useAppBar } from "../appbar";
import { CardSheet } from "../CardSheet";
import "../phone.css";
import "./team-phone.css";
import { formatAgo } from "../../lib/time";

/* Literal keys (no template), so the i18n key check sees each one. */
const LABEL: Record<AgentStatus, string> = {
  working: "team.status.working",
  idle: "team.status.idle",
  done: "team.status.done",
  blocked: "team.status.blocked",
  unknown: "team.status.unknown",
};

export default function TeamPhone() {
  const { t } = useT();
  const team = useTeam();
  const [params, setParams] = useSearchParams();
  const [now, setNow] = useState(() => Date.now());
  /* the sheet holds only WHICH agent (and what opened it): what it shows is read from the current snapshot on every render, so it stays live. An agent name is unique
     only within its session (docs/team.md), so the pair (session, agent) is the key. */
  const [open, setOpen] = useState<{ session: string; name: string; opener: HTMLElement } | null>(null);
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(id);
  }, []);
  const snapshot = team.data;
  const reported = snapshot !== undefined && snapshot.ts !== "";
  const age = reported ? now - new Date(snapshot.ts).getTime() : 0;
  const updatedAgo = reported ? formatAgo(t, snapshot.ts, { sentence: true, now }) : "";
  const quiet = reported ? formatAgo(t, snapshot.ts, { kind: "age", now }) : "";
  const title = useMemo(() => {
    const updated = !reported ? "" : age < 60_000 ? t("team.updatedNow") : t("team.updated", { ago: updatedAgo });
    return <>{t("team.title")}<small>{updated}</small></>;
  }, [t, reported, age, updatedAgo]);
  useAppBar({ title });

  const sessions = snapshot?.sessions ?? [];
  const all = sessions.flatMap((s) => s.agents);
  const counts = countByStatus(all);
  const current = open ? sessions.find((x) => x.name === open.session)?.agents.find((a) => a.name === open.name) : undefined;
  if (open && snapshot !== undefined && !current) setOpen(null); // the agent has left the snapshot: the sheet closes
  const wanted = AGENT_STATUSES.find((s) => s === params.get("state")) ?? null;
  const pick = (s: AgentStatus) => setParams((cur) => { const next = new URLSearchParams(cur); if (wanted === s) next.delete("state"); else next.set("state", s); return next; }, { replace: true });

  return (
    <main data-testid="page-team">
      <div className="phone-page">
        <PostmanRow />
        <LoadError query={team} what={t("team.loadError")} />
        {snapshot !== undefined && !reported ? <p className="phone-empty" role="status">{t("team.neverReported")}</p> : null}
        {reported && age > SNAPSHOT_FRESH_MS ? <p className="phone-empty" role="status" data-testid="team-stale">{t("team.stale", { ago: quiet })}</p> : null}
        {reported && sessions.length === 0 ? <p className="phone-empty">{t("team.empty")}</p> : null}
        {all.length > 0 || wanted !== null ? (
          <div className="segmented-scroll" role="group" aria-label={t("team.summary")}>
            {AGENT_STATUSES.filter((s) => counts[s] > 0 || s === wanted).map((s) => (
              <Button key={s} variant="segmented" pressed={wanted === s} onClick={() => pick(s)}>{t(LABEL[s])} <span className="n">{counts[s]}</span></Button>
            ))}
          </div>
        ) : null}
        {wanted !== null && counts[wanted] === 0 ? <p className="phone-empty">{t("mobile.team.noneInState", { state: t(LABEL[wanted]).toLowerCase() })}</p> : null}
        <div data-testid="team-sessions">
          {sessions.map((s) => <Session key={s.name} session={s} wanted={wanted} onOpen={(agent, opener) => setOpen({ session: s.name, name: agent.name, opener })} />)}
        </div>
      </div>
      {open && current ? <AgentSheet agent={current} opener={open.opener} onClose={() => setOpen(null)} /> : null}
    </main>
  );
}

function Session({ session, wanted, onOpen }: { session: TeamSession; wanted: AgentStatus | null; onOpen: (a: TeamAgent, opener: HTMLElement) => void }) {
  const { t } = useT();
  /* lanes, flat: a lead and then its workers, the snapshot's order */
  const agents = groupLanes(session.agents).flatMap((l) => [l.lead, ...l.workers]).filter((a) => wanted === null || agentStatus(a.status) === wanted);
  if (wanted !== null && agents.length === 0) return null;
  return (
    <section aria-labelledby={`team-session-${session.name}-title`} data-testid={`team-session-${session.name}`}>
      <div className="phone-section-head"><h2 id={`team-session-${session.name}-title`}>{session.name}</h2></div>
      {session.agents.length === 0 ? <p className="phone-empty">{t("team.sessionEmpty")}</p> : null}
      <ul className="phone-list" data-testid={`team-lanes-${session.name}`}>
        {agents.map((a) => (
          <li key={a.name} data-testid={`team-agent-${a.name}`}>
            <button type="button" className="row-stack" aria-haspopup="dialog" onClick={(e) => onOpen(a, e.currentTarget)}>
              <span className="lead"><Avatar kind="agent" name={a.name} /></span>
              <span className="row-stack-title">{a.name}</span>
              <span className="row-stack-meta">{a.contextLine ?? t("team.noContext")}</span>
              <span className="trail"><AgentStatusChip status={a.status} /></span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/* One agent: its state, its last report, the tickets it works on (the same summary the chat shows; only for the people who may chat) and Message (the chat's own action). */
function AgentSheet({ agent, opener, onClose }: { agent: TeamAgent; opener: HTMLElement; onClose: () => void }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const blocked = useBlockedSentence()(agent.name);
  const feature = useBubblesFeature(isAdmin);
  const { agents } = useBubblesData();
  const known = liveLeadOf(agents.data?.agents, agent.name);
  const canMessage = chatCanOpen(isAdmin, feature.data, known);
  const summary = useAgentSummary(agent.name, isAdmin && !!known);
  const tickets = summary.data?.tickets ?? [];
  return (
    <CardSheet
      title={agent.name}
      onClose={onClose}
      opener={opener}
      footer={<>
        <Button onClick={onClose}>{t("common.close")}</Button>
        {canMessage ? <Button variant="primary" onClick={() => { onClose(); openChat(agent.name); }}>{t("mobile.team.message")}</Button> : null}
      </>}
    >
      <div className="team-sheet">
        <p className="team-sheet-chips">
          <AgentStatusChip status={agent.status} />
          {agent.unsentInput ? <UnsentInputChip kind={agent.unsentInput} /> : null}
        </p>
        {blocked ? <BlockedNote text={blocked} /> : null}
        <h3 className="team-sheet-h">{t("mobile.team.lastReport")}</h3>
        <p className="team-sheet-text">{agent.contextLine ?? t("team.noContext")}</p>
        {tickets.length > 0 ? (
          <>
            <h3 className="team-sheet-h">{t("mobile.team.workingOn")}</h3>
            <ul className="team-sheet-tickets">
              {tickets.map((k) => (
                <li key={k.id}><Link to={`/t/${k.key}`} onClick={onClose}><Chip.Status value={k.status} iconOnly /> <span className="list-key">{k.key}</span> {k.title}</Link></li>
              ))}
            </ul>
          </>
        ) : null}
      </div>
    </CardSheet>
  );
}
