import type { TeamSession } from "../../api/types";
import { useT } from "../../i18n";
import { Card } from "../primitives";
import { AgentRow } from "./AgentRow";
import { AgentStatusChip } from "./AgentStatusChip";
import { AGENT_STATUSES, countByStatus, groupLanes } from "./lanes";

export function SessionCard({ session }: { session: TeamSession }) {
  const { t } = useT();
  const lanes = groupLanes(session.agents);
  const counts = countByStatus(session.agents);
  const n = session.agents.length;
  return (
    <Card as="section" data-testid={`team-session-${session.name}`} aria-labelledby={`team-session-${session.name}-title`}>
      <Card.Header
        titleId={`team-session-${session.name}-title`}
        title={
          <>
            {session.name}
            <span className="team-count">{t(n === 1 ? "team.agents.one" : "team.agents.other", { n })}</span>
          </>
        }
        action={
          <span className="team-summary" aria-label={t("team.summary")}>
            {AGENT_STATUSES.filter((s) => counts[s] > 0).map((s) => (
              <span key={s} className="team-summary-item">
                <AgentStatusChip status={s} />
                <span className="team-count">{counts[s]}</span>
              </span>
            ))}
          </span>
        }
      />
      {n === 0 ? <Card.State>{t("team.sessionEmpty")}</Card.State> : null}
      <ul className="list" data-testid={`team-lanes-${session.name}`}>
        {lanes.map(({ lead, workers }) => (
          <li key={lead.name} className="team-lane" data-testid={`team-lane-${lead.name}`} aria-label={t("team.lane", { name: lead.name })}>
            <AgentRow agent={lead} />
            {workers.length > 0 ? (
              <ul className="team-workers" aria-label={t(workers.length === 1 ? "team.workers.one" : "team.workers.other", { n: workers.length })}>
                {workers.map((w) => (
                  <li key={w.name}>
                    <AgentRow agent={w} worker />
                  </li>
                ))}
              </ul>
            ) : null}
          </li>
        ))}
      </ul>
    </Card>
  );
}
