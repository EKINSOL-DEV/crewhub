/* Grouping for the team page: a lead lane with its short-lived workers (`TeamAgent.lead`). */
import type { TeamAgent } from "../../api/types";

export const AGENT_STATUSES = ["working", "idle", "done", "blocked", "unknown"] as const;
export type AgentStatus = (typeof AGENT_STATUSES)[number];

export const agentStatus = (s: string): AgentStatus => ((AGENT_STATUSES as readonly string[]).includes(s) ? (s as AgentStatus) : "unknown");

export interface Lane {
  lead: TeamAgent;
  workers: TeamAgent[];
}

/* The API says who each agent works for (`lead`, from the same rule that credits workers with their lead's tickets:
   an agent `<stem>-<x>` in the session of the registered `<stem>-lead`). An agent with a lead that is in the session
   goes under it; everything else leads its own lane. The order of the snapshot is kept. */
export function groupLanes(agents: TeamAgent[]): Lane[] {
  const names = new Set(agents.map((a) => a.name));
  const leadOf = (a: TeamAgent): string | null => (a.lead && a.lead !== a.name && names.has(a.lead) ? a.lead : null);
  const lanes = new Map<string, Lane>();
  for (const a of agents) if (leadOf(a) === null) lanes.set(a.name, { lead: a, workers: [] });
  for (const a of agents) lanes.get(leadOf(a) ?? "")?.workers.push(a);
  return [...lanes.values()];
}

export function countByStatus(agents: TeamAgent[]): Record<AgentStatus, number> {
  const out: Record<AgentStatus, number> = { working: 0, idle: 0, done: 0, blocked: 0, unknown: 0 };
  for (const a of agents) out[agentStatus(a.status)] += 1;
  return out;
}
