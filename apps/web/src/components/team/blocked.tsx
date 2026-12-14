/* CL-285 C: a pane that waits on a question of its own (Claude Code's "requires approval") is `blocked` in herdr's word, and the team probe's snapshot
   carries it. The web only SAYS it, in the same sentence at every place; crewhub never sends a key press into such a dialog.
   Only a FRESH snapshot (under 120 s, the probe rewrites it every 30 s) says anything: an older one shows nothing, and an agent that is missing from a fresh
   snapshot is "not seen", never "blocked". The session in the sentence is the snapshot's own session of that agent. */
import type { ReactNode } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Chip } from "../primitives";
import { useTeam } from "../../api/team";
import { agentStatus } from "./lanes";

export const SNAPSHOT_FRESH_MS = 120_000;
export const POSTMAN = "postman";

/** `(agent name) => the herdr session whose pane waits on a question`, or null: not blocked, not seen, or no fresh snapshot to say. */
export function useBlockedPane(): (name: string) => string | null {
  const team = useTeam().data;
  const fresh = !!team && team.ts !== "" && Date.now() - Date.parse(team.ts) <= SNAPSHOT_FRESH_MS;
  return (name) => {
    if (!fresh || !name) return null;
    for (const session of team.sessions) {
      if (session.agents.some((a) => a.name === name && agentStatus(a.status) === "blocked")) return session.name;
    }
    return null;
  };
}

/** The sentence of the place: the agent's own pane, or the postman's (a queued message waits on it too). */
export function useBlockedSentence(): (name: string, who?: "agent" | "postman") => string | null {
  const { t } = useT();
  const pane = useBlockedPane();
  return (name, who = "agent") => {
    const session = pane(name);
    return session === null ? null : t(who === "postman" ? "team.blocked.postman" : "team.blocked.agent", { session });
  };
}

/** One sentence as a chip (an existing Chip, the wrapping variant): the chat, the Team page. `children` replaces the plain text when the sentence holds a link (CL-772: a ticket key). */
export function BlockedNote({ text, className, children }: { text: string; className?: string; children?: ReactNode }) {
  return (
    <Chip tone="delivery" className={`chip-wrap ${className ?? ""}`.trim()} data-state="blocked" data-testid="blocked-note" role="status" icon={<Icon name="alert" size="sm" />}>
      <span>{children ?? text}</span>
    </Chip>
  );
}
