/* CL-535: the state of a project's lead on Overview, from the Team snapshot. An agent is told apart by (its work session, its name): a name is unique only within a session, so the lead is looked up in the
   PROJECT's own session and nowhere else. No session known, no snapshot yet, or more than one agent of that name in the session: `unknown` (no state is shown, never another agent's). */
import type { TeamSnapshot } from "../../api/types";

export type LeadState = { kind: "agent"; status: string } | { kind: "gone" } | { kind: "unknown" };

export function leadState(team: TeamSnapshot | undefined, session: string | null | undefined, leadId: string): LeadState {
  if (!team || !session) return { kind: "unknown" };
  const found = team.sessions.filter((s) => s.name === session).flatMap((s) => s.agents).filter((a) => a.name === leadId);
  if (found.length > 1) return { kind: "unknown" };
  return found.length === 1 ? { kind: "agent", status: found[0].status } : { kind: "gone" };
}
