/* The Automations graph is a VIEW (CL-496 S2): this pure function derives its nodes and arrows from the automations; nothing about the graph is stored except where the nodes sit.
   A node exists only while an automation uses it (an empty project is an empty graph). An automation is ONE thing; in the graph it is one arrow per step, and all of its arrows open the same automation.
   Node ids are stable and derived, never random: m:<moment>, w:<who>, l:<label>. They are the keys of the saved layout (server: 1-64 characters of [a-z0-9:_-]). */
import { type AutomationAction, type AutomationOut } from "@crewhub/plugin-sdk/pages";
import { readableActions, whenText } from "../sentence";

type T = (key: string, vars?: Record<string, string | number>) => string;

export type NodeKind = "moment" | "who" | "label";
export type ArrowState = "on" | "off" | "draft" | "proposed";

export interface GraphNode {
  id: string;
  kind: NodeKind;
  title: string;
  hint: string;
  /** a moment's status colour var (a token), when it has one */
  dot?: string;
  /** the agent id a Who node stands for, when its title is the display name (a box put there with the toolbar) */
  value?: string;
  /** put on the graph with the toolbar (CL-519): it stays until the person removes it, with or without an automation */
  kept?: boolean;
}
/** What a kept box's id cannot say: the project's agents and labels, to give the box its proper name. */
export interface KeptLookup { agents: { id: string; label: string }[]; labels: { name: string }[] }
export interface GraphArrow {
  id: string;
  automationId: string;
  from: string;
  to: string;
  /** the automation's name; the later steps of an automation say "then ..." instead */
  name: string;
  state: ArrowState;
  step: "primary" | "secondary";
  /** the short words of what the arrow does (a row on the node it leaves) */
  does: string;
}
export interface Graph { nodes: GraphNode[]; arrows: GraphArrow[] }

/** The order the moments are listed in, and so the order their nodes are placed in. */
const MOMENT_ORDER = ["created", "assigned", "backlog", "planned", "in_progress", "review", "done", "archived", "release", "quiet"];
const STATUS_DOT: Record<string, string> = { backlog: "var(--status-backlog)", planned: "var(--status-planned)", in_progress: "var(--status-progress)", review: "var(--status-review)", done: "var(--status-done)" };

/** `[a-z0-9:_-]`, at most 64 characters: what the server accepts as a node id. */
const slugOf = (s: string) => s.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 56) || "x";

function momentKey(a: AutomationOut): string {
  const w = a.when;
  if (w.type === "moved") return w.to;
  if (w.type === "release_published") return "release";
  return w.type;
}

/** The node a kept box's id stands for (`m:`, `w:` or `l:`), or null for an id this version does not know. */
function keptNode(t: T, id: string, lookup?: KeptLookup): GraphNode | null {
  const key = id.slice(2);
  if (id.startsWith("m:")) {
    if (!MOMENT_ORDER.includes(key)) return null;
    return { id, kind: "moment", dot: STATUS_DOT[key], title: key === "backlog" ? t("status.backlog") : t(`automations.moment.${key}`), hint: t(`automations.graph.moment.${key}`) };
  }
  if (id === "w:lead") return { id, kind: "who", title: t("automations.graph.lead"), hint: t("automations.graph.lead.hint") };
  if (id === "w:person") return { id, kind: "who", title: t("automations.graph.person"), hint: t("automations.graph.person.hint") };
  if (id.startsWith("w:agent-")) {
    const agent = lookup?.agents.find((a) => slugOf(a.id) === key.slice("agent-".length));
    return { id, kind: "who", title: agent?.label ?? key.slice("agent-".length), value: agent?.id, hint: t("automations.graph.agent.hint") };
  }
  if (id === "l:_checklist") return { id, kind: "label", title: t("automations.graph.checklist"), hint: t("automations.graph.checklist.hint") };
  if (id === "l:_report") return { id, kind: "label", title: t("automations.graph.report"), hint: t("automations.graph.report.hint") };
  if (id.startsWith("l:")) return { id, kind: "label", title: lookup?.labels.find((l) => slugOf(l.name) === key)?.name ?? key, hint: t("automations.graph.label.hint") };
  return null;
}

/** The node id of a project's agent / label, as `deriveGraph` makes it (the toolbar adds boxes by id). */
export const agentNodeId = (agentId: string) => `w:agent-${slugOf(agentId)}`;
export const labelNodeId = (name: string) => `l:${slugOf(name)}`;

export function deriveGraph(t: T, automations: AutomationOut[], kept: string[] = [], lookup?: KeptLookup): Graph {
  const nodes = new Map<string, GraphNode>();
  const arrows: GraphArrow[] = [];

  const moment = (key: string): string => {
    const id = `m:${key}`;
    if (!nodes.has(id)) {
      nodes.set(id, {
        id, kind: "moment", dot: STATUS_DOT[key],
        title: key === "backlog" ? t("status.backlog") : t(`automations.moment.${key}`),
        hint: t(`automations.graph.moment.${key}`),
      });
    }
    return id;
  };
  const who = (key: string, title: string, hint: string): string => {
    const id = `w:${key}`;
    if (!nodes.has(id)) nodes.set(id, { id, kind: "who", title, hint });
    return id;
  };
  const label = (key: string, title: string, hint: string): string => {
    const id = `l:${key}`;
    if (!nodes.has(id)) nodes.set(id, { id, kind: "label", title, hint });
    return id;
  };

  /* where a step leads, and the short words of it */
  const target = (a: AutomationAction, removed: AutomationOut["agentRemoved"]): { to: string; does: string } => {
    if (a.type === "add_label") return { to: label(slugOf(a.label), a.label, t("automations.graph.label.hint")), does: t("automations.graph.does.addLabel") };
    if (a.type === "add_checklist") return { to: label("_checklist", t("automations.graph.checklist"), t("automations.graph.checklist.hint")), does: t("automations.graph.does.addChecklist") };
    if (a.type === "write_report") return { to: label("_report", t("automations.graph.report"), t("automations.graph.report.hint")), does: t("automations.graph.does.writeReport") };
    if (a.type === "ask_person") return { to: who("person", t("automations.graph.person"), t("automations.graph.person.hint")), does: t("automations.graph.does.askPerson") };
    const lead = a.agent === "@lead";
    const gone = removed?.name === a.agent && !removed.again; // a new agent with the name is an agent of this project
    const to = lead ? who("lead", t("automations.graph.lead"), t("automations.graph.lead.hint")) : who(`agent-${slugOf(a.agent)}`, a.agent, t(gone ? "automations.graph.agent.removed" : "automations.graph.agent.hint"));
    return { to, does: t(a.type === "ask" ? "automations.graph.does.ask" : "automations.graph.does.sendTo") };
  };

  for (const a of automations) {
    if (a.deletedAt) continue;
    const state: ArrowState = a.state === "on" || a.state === "off" || a.state === "proposed" ? a.state : "draft";
    const base = { automationId: a.id, name: a.name, state };
    const here = momentKey(a);
    let first = true;
    /* a move from a status to another is itself an arrow between the two moments; its steps then leave the moment it moves to */
    if (a.when.type === "moved" && a.when.from) {
      arrows.push({ ...base, id: `${a.id}:move`, from: moment(a.when.from), to: moment(here), step: "primary", does: whenText(t, a.when) });
      first = false;
    }
    const start = moment(here);
    if (a.unreadableActions?.length) {
      arrows.push({ ...base, id: `${a.id}:unreadable`, from: start, to: label("_unreadable", "…", t("automations.actionsUnreadable")), step: first ? "primary" : "secondary", does: "…" });
      first = false;
    }
    readableActions(a).forEach((act, i) => {
      const { to, does } = target(act, a.agentRemoved);
      arrows.push({ ...base, id: `${a.id}:${i}`, from: start, to, step: first ? "primary" : "secondary", does });
      first = false;
    });
  }

  /* the boxes put there with the toolbar: one that an automation uses is marked, one that nothing uses is a node of its own */
  for (const id of kept) {
    const used = nodes.get(id);
    if (used) used.kept = true;
    else {
      const n = keptNode(t, id, lookup);
      if (n) nodes.set(id, { ...n, kept: true });
    }
  }

  const rank = (n: GraphNode) => (n.kind === "moment" ? MOMENT_ORDER.indexOf(n.id.slice(2)) : n.kind === "who" ? 100 : 200);
  const sorted = [...nodes.values()].sort((x, y) => rank(x) - rank(y) || x.id.localeCompare(y.id));
  return { nodes: sorted, arrows };
}

/** For one node: the arrows that arrive (left rows) and leave (right rows), in the order the automations come. */
export function rowsOf(graph: Graph, nodeId: string): { ins: GraphArrow[]; outs: GraphArrow[] } {
  return { ins: graph.arrows.filter((r) => r.to === nodeId), outs: graph.arrows.filter((r) => r.from === nodeId) };
}
