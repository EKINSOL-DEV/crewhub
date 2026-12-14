import type { TeamAgent } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { AgentStatusChip } from "./AgentStatusChip";
import { BlockedNote, useBlockedSentence } from "./blocked";
import { UnsentInputChip } from "./UnsentInputChip";

export function AgentRow({ agent, worker }: { agent: TeamAgent; worker?: boolean }) {
  const { t } = useT();
  const blocked = useBlockedSentence()(agent.name);
  return (
    <div className="team-agent" data-testid={`team-agent-${agent.name}`} data-worker={worker ? "" : undefined}>
      <Avatar kind="agent" name={agent.name} />
      <span className="team-agent-main">
        <span className="team-agent-name">{agent.name}</span>
        <span className="team-agent-context" title={agent.contextLine ?? undefined}>
          {agent.contextLine ?? <span className="team-agent-none">{t("team.noContext")}</span>}
        </span>
        {blocked ? <BlockedNote text={blocked} /> : null}
      </span>
      <span className="team-agent-chips">
        {agent.unsentInput ? <UnsentInputChip kind={agent.unsentInput} /> : null}
        <AgentStatusChip status={agent.status} />
      </span>
    </div>
  );
}
