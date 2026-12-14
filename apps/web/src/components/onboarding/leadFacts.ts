/* What the lead step knows about the Inbox's lead and the postman (CL-268 piece 5), all from facts the server already gives: the Inbox project's lead (the
   projects list), its agent row with its lane and last-seen time (`GET /api/agents`), the postman's row, and the team snapshot (`ts` empty = no probe has ever
   reported). Nothing is guessed: a missing fact is `null`. */
import { useAgentsDetailPolled } from "../../api/agents";
import type { AgentDetailOut } from "../../api/types";
import { useProjectsAuthed } from "../board/queries";
import { POSTMAN } from "../team/blocked";
import { useTeam } from "../../api/team";

const PLAIN = /^[A-Za-z0-9._-]+$/;
const quote = (value: string) => (PLAIN.test(value) ? value : `'${value.replace(/'/g, `'\\''`)}'`);

/** The ONE next command for this install: `crewhub setup --session <s>` with the session of the lead's row; the plain `crewhub setup` where the session is
    `default` (the command's own default) or unknown. */
export function leadSetupCommand(session: string | null | undefined): string {
  return !session || session === "default" ? "crewhub setup" : `crewhub setup --session ${quote(session)}`;
}

/** The workspace of a lane: its session and the part of the pane id before the colon (`w1:p2` is workspace `w1`). */
const space = (agent: AgentDetailOut | null) => (agent?.lane ? `${agent.lane.session}/${(agent.lane.pane ?? "").split(":")[0]}` : null);

export interface LeadFacts {
  lead: AgentDetailOut | null;
  /** The postman's lane is in the same session and workspace as the lead's (the one-sitting road puts them side by side). */
  postmanInSameSpace: boolean;
  /** true: the team probe never reported (a Mac has none); false: it has; null: not known yet. */
  noProbe: boolean | null;
}

export function useLeadFacts(): LeadFacts {
  const inboxLead = useProjectsAuthed().data?.projects.find((p) => p.slug === "inbox")?.lead.id ?? null;
  const agents = useAgentsDetailPolled().data?.agents;
  const team = useTeam().data;
  const lead = (inboxLead && agents?.find((a) => a.id === inboxLead)) || null;
  const postman = agents?.find((a) => a.id === POSTMAN) ?? null;
  const leadSpace = space(lead);
  return { lead, postmanInSameSpace: leadSpace !== null && leadSpace === space(postman), noProbe: team ? team.ts === "" : null };
}

/** The lead's own key was used within this long ago: a lead that was just started has not yet had time to show in the probe's snapshot. */
export const JUST_STARTED_MS = 180_000;
export const seenRecently = (lastSeenAt: string | null | undefined, now = Date.now()) => !!lastSeenAt && now - Date.parse(lastSeenAt) < JUST_STARTED_MS;

/* CL-334: what the assistant step shows, as one pure decision (tested): the line under the command ("the app's own command" in the desktop app,
   no line elsewhere: the hint above already says where to run it), and whether the "is running" card (dispatch) may show: only when the assistant really answered. What is missing is
   said once, in the frame's box, never here. */
export function leadStepShows(o: { started: boolean; ready: boolean; missing: readonly string[]; snapshotMissing: boolean; isDesktop: boolean; gone: boolean }) {
  return {
    commandLineKey: o.isDesktop ? "onboarding.lead.cli.app" : null,
    runningCard: !o.gone && o.started && (o.ready || o.missing.includes("dispatch_gated") || o.snapshotMissing),
  };
}
