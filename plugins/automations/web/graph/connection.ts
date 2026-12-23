/* Drawing an arrow (CL-496 S4, design note §5): which two nodes may be joined, and the draft a join starts. An arrow leaves a Moment and arrives at a Who, a Label (a Checklist or a Report is a label-kind
   node) or, for a `moved`, another Moment. The draft only SEEDS the builder form: nothing is saved but by the builder's own Save, through the same validator. */
import { type AutomationAction, type AutomationStatus, type AutomationWhen, STATUSES } from "@crewhub/plugin-sdk/pages";
import { emptyDraft, type Draft } from "../builder/draft";
import type { GraphNode } from "./derive";

const MOVED_TO = ["planned", "in_progress", "review", "done"];

export type Joined = { draft: Draft } | { why: string };

const momentOf = (n: GraphNode) => n.id.slice(2);

function whenOf(key: string): AutomationWhen | null {
  if (key === "created" || key === "assigned" || key === "archived") return { type: key };
  if (key === "release") return { type: "release_published" };
  if (key === "quiet") return { type: "quiet", in: "in_progress", minutes: 60 };
  if (MOVED_TO.includes(key)) return { type: "moved", from: null, to: key as "planned" | "in_progress" | "review" | "done" };
  return null;
}

function actionOf(target: GraphNode): AutomationAction | null {
  if (target.kind === "label") {
    if (target.id === "l:_checklist") return { type: "add_checklist", items: [""] };
    if (target.id === "l:_report") return { type: "write_report", title: "", summary: "" };
    return { type: "add_label", label: target.title };
  }
  if (target.kind === "who") {
    if (target.id === "w:person") return { type: "ask_person", person: "@creator", question: "" };
    return { type: "ask", agent: target.id === "w:lead" ? "@lead" : target.value ?? target.title, instruction: "" };
  }
  return null;
}

/** The pair, or why it is refused (an i18n key, shown as one line). */
export function join(source: GraphNode, target: GraphNode | undefined): Joined {
  if (!target) return { why: "automations.graph.why.nowhere" };
  if (source.kind !== "moment") return { why: "automations.graph.why.start" };
  if (target.kind === "moment") {
    const from = momentOf(source), to = momentOf(target);
    if (!(STATUSES as readonly string[]).includes(from) || !MOVED_TO.includes(to) || from === to) return { why: "automations.graph.why.moved" };
    return { draft: { ...emptyDraft(), when: { type: "moved", from: from as AutomationStatus, to: to as "planned" | "in_progress" | "review" | "done" } } };
  }
  const when = whenOf(momentOf(source));
  const action = actionOf(target);
  if (!when || !action) return { why: "automations.graph.why.start" };
  return { draft: { ...emptyDraft(), when, actions: [action] } };
}
