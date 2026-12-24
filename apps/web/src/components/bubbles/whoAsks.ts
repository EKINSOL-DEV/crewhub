import type { HistoryRef } from "../../api/types";
import type { useT } from "../../i18n";

/* CL-949: who asks the owner for a click. The fixed name of the agent first, for its shown name can be somebody's own words and two agents can have the same; the server
   sends that one on one line and cut short. In a sentence below it only the fixed name stands. */
export const whoAsks = (t: ReturnType<typeof useT>["t"], id: string, name: string) => (name === id ? id : t("agents.request.who", { id, name }));

/* CL-949: who did it, in a line of a history. An agent as above; the server sends the fixed name alone when the shown one of then is not known, and `now` when the agent
   has another fixed name today. A person as before. */
export function whoDid(t: ReturnType<typeof useT>["t"], who: HistoryRef): string {
  if (who.kind !== "agent") return who.displayName;
  const old = whoAsks(t, who.id, who.displayName);
  return who.now ? t("agents.history.now", { old, now: who.now }) : old;
}

/** The name its picture is found by, and the same letter in every line: the shown one of an agent can be cut short or of another moment. */
export const faceOf = (who: HistoryRef) => (who.kind === "agent" ? who.id : who.displayName);
