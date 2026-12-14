/* Agent status chip: `Chip.Dot` (`chip-dot`), dot shape + colour + label. */
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import { agentStatus, type AgentStatus } from "./lanes";

/* Literal keys (no template), so the i18n key check sees each one. */
const LABEL: Record<AgentStatus, string> = {
  working: "team.status.working",
  idle: "team.status.idle",
  done: "team.status.done",
  blocked: "team.status.blocked",
  unknown: "team.status.unknown",
};

export function AgentStatusChip({ status }: { status: string }) {
  const { t } = useT();
  const s = agentStatus(status);
  return (
    <Chip.Dot tone={s}>{t(LABEL[s])}</Chip.Dot>
  );
}
