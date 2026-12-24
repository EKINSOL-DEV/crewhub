import type { useT } from "../../i18n";

/* CL-949: who asks the owner for a click. The fixed name of the agent first, for its shown name can be somebody's own words and two agents can have the same; the server
   sends that one on one line and cut short. In a sentence below it only the fixed name stands. */
export const whoAsks = (t: ReturnType<typeof useT>["t"], id: string, name: string) => (name === id ? id : t("agents.request.who", { id, name }));
