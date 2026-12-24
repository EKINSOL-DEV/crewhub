/* The builder's DRAFT (CL-312 S3): what the person is making. It lives in the page; only the person's Save writes it (POST, or PUT with the version). */
import { type AutomationAction, type AutomationFilters, type AutomationOut, type AutomationWhen } from "@crewhub/plugin-sdk/pages";
import { readableActions, readableFilters } from "../sentence";

export type SaveState = "on" | "off";

export interface Draft {
  name: string;
  when: AutomationWhen | null;
  filters: AutomationFilters;
  actions: AutomationAction[];
  stopAfter: boolean;
  /** "After saving": switch it on, or keep it off for now (an edit keeps what the automation has). */
  state: SaveState;
}

export const emptyDraft = (): Draft => ({ name: "", when: null, filters: {}, actions: [], stopAfter: false, state: "on" });

/** The place of a removed agent starts empty (CL-953), so that a person chooses who does it now, also when a new agent has the name. */
const chosenAgain = (a: AutomationOut): AutomationAction[] =>
  readableActions(a).map((x) => ("agent" in x && a.agentRemoved && x.agent === a.agentRemoved.name ? { ...x, agent: "" } : x));

export const draftOf = (a: AutomationOut): Draft => ({
  name: a.name, when: a.when, filters: readableFilters(a), actions: chosenAgain(a), stopAfter: a.stopAfter, state: a.state === "off" ? "off" : "on",
});

/** The rule as the server's validator reads it (`POST .../validate {automation}`): no id, version or moment. */
export const ruleOf = (d: Draft): Record<string, unknown> => ({ name: d.name.trim(), when: d.when, filters: d.filters, actions: d.actions, stopAfter: d.stopAfter, state: d.state });

export const sameDraft = (a: Draft, b: Draft): boolean => JSON.stringify(ruleOf(a)) === JSON.stringify(ruleOf(b));

