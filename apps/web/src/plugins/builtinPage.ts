/* CL-860: what a built-in plugin's page knows about itself: whose page it is. Core sets it round the page (`builtinPages.tsx`). */
import { createContext, useCallback, useContext, useMemo } from "react";
import { I18N, useT as useAppT, type Vars } from "../i18n";
import { coreRoad, type BuiltinId } from "./coreRoads";
import type { PluginApi } from "./sdk";

export const BuiltinContext = createContext<BuiltinId | null>(null);

function useBuiltin(): BuiltinId {
  const id = useContext(BuiltinContext);
  if (id === null) throw new Error("only a page of a built-in plugin can use this");
  return id;
}

/** The existing server routes this plugin's pages may call (`coreRoads.ts`). */
export function useCore(): PluginApi {
  const id = useBuiltin();
  return useMemo(() => coreRoad(id), [id]);
}

/** The words: the plugin's own (its i18n/en.json) first, then the app's shared ones. */
export function useT() {
  const id = useBuiltin();
  const { t: app, lang } = useAppT();
  const t = useCallback((key: string, vars?: Vars) => app((I18N[lang] ?? I18N.en)[`plugin.${id}.${key}`] === undefined ? key : `plugin.${id}.${key}`, vars), [app, id, lang]);
  return { t, lang };
}
