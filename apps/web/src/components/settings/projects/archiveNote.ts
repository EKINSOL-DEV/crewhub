/* CL-542: the line the owner's confirm step of an archive shows when the project's lead is RUNNING now and leads other live projects (the case where the server's refusal "Stop its lead first" does not apply):
   "loop-lead is running and leads 2 other projects". The same rule as the server's `archive_lead_note` (the delegated request's card): the lead is running when the Team snapshot lists it in the project's own session
   (`leadState`, CL-535); the other projects are the live ones the list shows with the same lead. Null when it does not apply (or when it cannot be known: no session, no snapshot yet). */
import type { ProjectOut, TeamSnapshot } from "../../../api/types";
import { leadState } from "../../overview/leadState";

export function archiveLeadNote(project: ProjectOut, live: readonly ProjectOut[], team: TeamSnapshot | undefined): { lead: string; count: number } | null {
  const count = live.filter((p) => p.slug !== project.slug && p.lead.id === project.lead.id && !p.archivedAt).length;
  if (count === 0 || leadState(team, project.herdrSession, project.lead.id).kind !== "agent") return null;
  return { lead: project.lead.id, count };
}
