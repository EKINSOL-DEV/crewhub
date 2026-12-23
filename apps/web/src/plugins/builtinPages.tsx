/* CL-860: the whole pages that built-in plugins bring. This is a FIXED list, built with the app: an outside plugin cannot bring a page, and a page loads whatever the state of the plugin's server part is
   (left out, missing, broken, removed or switched off). The addresses are core's (`routes.tsx`). The styles of the pages stay here for now. */
import type { ComponentType } from "react";
import automations from "@plugins/automations/web/pages";
import { BuiltinContext } from "./builtinPage";
import type { BuiltinId } from "./coreRoads";
import "../components/board/board.css";
import "../components/automations/automations.css";
import "../components/automations/builder/builder.css";
import "../mobile/phone.css";
import "../mobile/pages/projectphone.css";
import "../mobile/pages/automations-phone.css";

const PAGES = { automations } satisfies Record<BuiltinId, Record<string, ComponentType>>;
type Pages = typeof PAGES;

export function BuiltinPage<I extends BuiltinId>({ id, page }: Readonly<{ id: I; page: keyof Pages[I] & string }>) {
  const Page = (PAGES[id] as Record<string, ComponentType>)[page];
  return <BuiltinContext.Provider value={id}><Page /></BuiltinContext.Provider>;
}
