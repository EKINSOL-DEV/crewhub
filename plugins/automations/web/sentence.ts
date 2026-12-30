/* One automation as one sentence (CL-312 S1b): "When a ticket is created with the label social, send it to social-specialist." Plain TEXT only: a name, a label or an instruction is shown as it is,
   never as markup (the server refuses `<`, `>` and `](` in an instruction, and this page never interprets one). All words come through i18n. */
import { type AutomationAction, type AutomationFilters, type AutomationMoment, type AutomationOut, type AutomationWhen } from "@crewhub/plugin-sdk/pages";

type T = (key: string, vars?: Record<string, string | number>) => string;

/** The moments in the order the tab shows them when the schema is not (yet) known; the server's `schema.moments` wins. */
export const MOMENT_FALLBACK: AutomationMoment[] = ["created", "planned", "in_progress", "review", "done", "archived", "release"];

const agentWord = (t: T, agent: string) => (agent === "@lead" ? t("automations.agent.lead") : agent);

export function whenText(t: T, when: AutomationWhen): string {
  if (when.type === "moved") {
    return when.from ? t("automations.when.movedFrom", { from: t(`status.${when.from}`), to: t(`status.${when.to}`) }) : t("automations.when.movedTo", { to: t(`status.${when.to}`) });
  }
  if (when.type === "quiet") return t("automations.when.quietFor", { minutes: String(when.minutes), status: t(`status.${when.in}`) });
  return t(`automations.when.${when.type}`);
}

export function filterParts(t: T, f: AutomationFilters): string[] {
  const out: string[] = [];
  if (f.kind) out.push(t("automations.filter.kind", { kind: t(`kind.${f.kind}`) }));
  if (f.priority) out.push(t("automations.filter.priority", { priority: t(`priority.${f.priority}`) }));
  if (f.label) out.push(t("automations.filter.label", { label: f.label }));
  if (f.to) out.push(f.to.role ? t("automations.filter.to.role", { role: f.to.role }) : t(`automations.filter.to.${f.to.kind ?? "agent"}`));
  if (f.by) out.push("id" in f.by ? t("automations.filter.by.id", { id: f.by.id }) : t(`automations.filter.by.${f.by.kind}`));
  if (f.template) out.push(t("automations.filter.template", { template: f.template }));
  if (f.madeBy) out.push("id" in f.madeBy ? t("automations.filter.madeById", { id: f.madeBy.id }) : t(`automations.filter.madeBy.${f.madeBy.kind}`));
  return out;
}

export function actionText(t: T, a: AutomationAction): string {
  if (a.type === "add_label") return t("automations.action.addLabel", { label: a.label });
  if (a.type === "send_to") return t("automations.action.sendTo", { agent: agentWord(t, a.agent) });
  if (a.type === "add_checklist") return t("automations.action.addChecklist", { title: a.title || t("checklist.defaultTitle"), count: a.items.length });
  if (a.type === "write_report") return t("automations.action.writeReport", { title: a.title });
  if (a.type === "ask_person") return t("automations.action.askPerson", { person: a.person === "@creator" ? t("automations.person.creator") : a.person, question: a.question });
  return a.skill
    ? t("automations.action.askSkill", { agent: agentWord(t, a.agent), skill: a.skill, instruction: a.instruction })
    : t("automations.action.ask", { agent: agentWord(t, a.agent), instruction: a.instruction });
}

/** What can be read of its filters; `noticeOf` says that there is more. */
export const readableFilters = (a: Pick<AutomationOut, "filters"> & { unreadableFilters?: string[] }): AutomationFilters =>
  a.unreadableFilters?.length ? Object.fromEntries(Object.entries(a.filters).filter(([name]) => !a.unreadableFilters?.includes(name))) : a.filters;

const PARTS: Record<string, Record<string, "" | []>> = {
  add_label: { label: "" }, ask: { agent: "", instruction: "" }, send_to: { agent: "" },
  ask_person: { person: "", question: "" }, add_checklist: { items: [] }, write_report: { title: "" },
};

/** A stored action can miss a part, or hold another kind of thing there: it is empty then, so a page still draws. */
const whole = (action: AutomationAction): AutomationAction => {
  const stored = action as unknown as Record<string, unknown>;
  const wrong = Object.entries(PARTS[action.type] ?? {}).filter(([name, empty]) => Array.isArray(empty) ? !Array.isArray(stored[name]) : typeof stored[name] !== "string");
  return wrong.length ? { ...action, ...Object.fromEntries(wrong) } as AutomationAction : action;
};

export const readableActions = (a: Pick<AutomationOut, "actions"> & { unreadableActions?: number[] }): AutomationAction[] =>
  a.actions.filter((_, at) => !a.unreadableActions?.includes(at)).map(whole);

export function sentenceOf(t: T, a: Pick<AutomationOut, "when" | "filters" | "actions" | "stopAfter"> & { unreadableFilters?: string[]; unreadableActions?: number[] }): string {
  const head = [whenText(t, a.when), ...filterParts(t, readableFilters(a))].join(", ");
  const tail = readableActions(a).map((x) => actionText(t, x)).join("; ") || "…";
  return `${t("automations.sentence", { when: head, then: tail })}${a.stopAfter ? ` ${t("automations.stopAfter")}` : ""}`;
}

/** The automations of one moment, in the server's order (position, id). */
export const inMoment = (list: AutomationOut[], moment: AutomationMoment): AutomationOut[] => list.filter((a) => a.moment === moment);

/** CL-952: the agent this names was removed. It is still on only when that was before a removal switched it off (CL-943). In the builder also that the name is in use again, because saving a draft there switches it on. */
export const removedText = (t: T, a: AutomationOut, builder = false) =>
  !a.agentRemoved ? "" : [t(a.state === "on" ? "automations.agentRemoved.on" : "automations.agentRemoved", { name: a.agentRemoved.name }), builder && a.agentRemoved.again ? t("automations.agentRemoved.again") : ""].filter(Boolean).join(" ");

/** Why this automation does nothing now, beside its sentence and on its own page: "" when there is nothing to say. */
export const noticeOf = (t: T, a: AutomationOut, builder = false) =>
  [a.unreadableFilters?.length ? t("automations.filterUnreadable") : "", a.unreadableActions?.length ? t("automations.actionsUnreadable") : "", removedText(t, a, builder)].filter(Boolean).join(" ");

/** The question before this goes on, when its agent was removed: who does it now. Only when there is a new agent with that name can it go on as it is. */
export const switchOnWords = (t: T, a: AutomationOut) => ({
  ask: t(a.agentRemoved?.again ? "automations.switchOn.ask" : "automations.switchOn.who", { name: a.agentRemoved?.name ?? "" }), choose: t("automations.switchOn.choose"), cancel: t("automations.switchOn.cancel"),
  confirm: a.agentRemoved?.again ? t("automations.switchOn.confirm", { name: a.agentRemoved.name }) : undefined,
});
