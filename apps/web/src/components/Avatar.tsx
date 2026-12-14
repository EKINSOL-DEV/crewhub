/* People are round, agents are square with a spark, the system is a dashed outline (kit.css). An agent with an uploaded picture (CL-584) shows
   it in the same square instead of the letter: the picture comes with `imageUrl`, else from the agents list (by id, or by display name when
   exactly one agent has it); the list is the one query the sidebar and the chat dock already hold. */
function useAgentImage(kind: PrincipalKind, name: string, given: string | null | undefined): string | null {
  const agents = useAgents(kind === "agent" && given === undefined).data?.agents;
  if (given !== undefined) return given;
  if (!agents) return null;
  const byName = agents.filter((a) => a.displayName === name);
  return (agents.find((a) => a.id === name) ?? (byName.length === 1 ? byName[0] : undefined))?.imageUrl ?? null;
}

import type { PrincipalKind } from "../api/types";
import { useAgents } from "../api/agents";
import { useT } from "../i18n";
import { Icon } from "./Icon";

export function Avatar({ kind, name, size = "sm", imageUrl }: { kind: PrincipalKind; name: string; size?: "xs" | "sm" | "lg" | "md"; imageUrl?: string | null }) {
  const { t } = useT();
  const picture = useAgentImage(kind, name, imageUrl);
  const cls = ["avatar", kind === "agent" ? "avatar-agent" : kind === "system" ? "avatar-system" : "", size === "md" ? "" : `avatar-${size}`]
    .filter(Boolean)
    .join(" ");
  return (
    <span className={cls} title={kind === "agent" ? t("avatar.agent", { name }) : name} aria-hidden="true">
      {kind === "agent" && picture ? <img src={picture} alt={name} width={128} height={128} loading="lazy" decoding="async" /> : kind === "system" ? <Icon name="spark" /> : Array.from(name.trim())[0] ?? "?"}
    </span>
  );
}
