/* CL-854: the words plugins bring for a ticket's status. A word lies on one built-in status, which the ticket keeps: every status menu lists it right under that status.
   Choosing the built-in status itself takes the word off; a move to another status says nothing about it (the server ends it). */
import { useEnabledPlugins } from "../../api/plugins";
import { STATUSES, type LabelColor, type PluginStatusOut, type Resolution, type Status } from "../../api/types";

export interface PluginWord {
  /** `<plugin>:<id>` */
  id: string;
  title: string;
  on: Status;
  color: LabelColor;
}

/** The words of the plugins that are on for this project. */
export function usePluginWords(slug: string): PluginWord[] {
  return useEnabledPlugins(slug).flatMap((p) => (p.statuses ?? []).map((s) => ({ id: `${p.id}:${s.id}`, title: s.title, on: s.on, color: s.color })));
}

export interface StatusChoice {
  value: string;
  status: Status;
  text: string;
  checked: boolean;
  /** What the move says about the word: an id, `null` for none, `undefined` for nothing. */
  word: string | null | undefined;
}

interface Stands {
  status: Status;
  resolution?: Resolution | null;
  pluginStatus?: PluginStatusOut | null;
}

/** Each built-in status, followed by the words that lie on it. */
export function statusChoices(t: (key: string) => string, ticket: Stands, words: readonly PluginWord[]): StatusChoice[] {
  const has = ticket.pluginStatus ?? null;
  return STATUSES.flatMap((s) => [
    { value: s, status: s, text: t(`status.${s}`), checked: ticket.status === s && !has && ticket.resolution !== "rejected", word: has && ticket.status === s ? null : undefined },
    ...words.filter((w) => w.on === s).map((w) => ({ value: w.id, status: s, text: w.title, checked: has?.id === w.id, word: w.id })),
  ]);
}
