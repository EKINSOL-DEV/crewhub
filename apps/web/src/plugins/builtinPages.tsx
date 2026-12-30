/* CL-860: the whole pages that built-in plugins bring. This is a FIXED list, built with the app: an outside plugin cannot bring a page, and a page loads whatever the state of the plugin's server part is
   (left out, missing, broken, removed or switched off). The addresses are core's (`routes.tsx`). The styles of the pages stay here for now. */
import type { ComponentType } from "react";
import automations from "@plugins/automations/web/pages";
import scheduledTasks from "@plugins/scheduled-tasks/web/pages";
import threads from "@plugins/threads/web/pages";
import { BuiltinContext } from "./builtinPage";
import type { BuiltinId } from "./coreRoads";
import "../components/board/board.css";
import "../components/automations/automations.css";
import "../components/automations/builder/builder.css";
import "../mobile/phone.css";
import "../mobile/pages/projectphone.css";
import "../mobile/pages/automations-phone.css";
import "../components/scheduled/scheduled.css";
import "../mobile/pages/scheduled-phone.css";
import "../components/ticket/ticket.css";
import "../components/bubbles/bubbles.css";
import "../mobile/flow.css";
import "../components/threads/threads.css";

const PAGES = { automations, "scheduled-tasks": scheduledTasks, threads } satisfies Record<BuiltinId, Record<string, ComponentType>>;
type Pages = typeof PAGES;

export function BuiltinPage<I extends BuiltinId>({ id, page }: Readonly<{ id: I; page: keyof Pages[I] & string }>) {
  const Page = (PAGES[id] as Record<string, ComponentType>)[page];
  return <BuiltinContext.Provider value={id}><Page /></BuiltinContext.Provider>;
}
