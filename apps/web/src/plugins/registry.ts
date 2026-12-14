/* The plugins built into this app (CL-259): every `plugins/<id>/web/index.tsx` found at build time. Installing a plugin is a
   deploy, so there is nothing to load at runtime; whether one is ON for a project is the server's answer (api/plugins.ts). */
import { useMemo } from "react";
import { pluginApi } from "../api/plugins";
import { useT } from "../i18n";
import { formatAgo, formatFuture, formatMoment } from "../lib/time";
import type { PluginSdk, PluginWeb, SdkVars } from "./sdk";

const modules = import.meta.glob<{ default: PluginWeb }>("@plugins/*/web/index.tsx", { eager: true });

const idOf = (path: string) => /\/plugins\/([^/]+)\/web\/index\.tsx$/.exec(path)?.[1] ?? "";

export const PLUGIN_WEB: Readonly<Record<string, PluginWeb>> = Object.fromEntries(
  Object.entries(modules).map(([path, m]) => [idOf(path), m.default]),
);

/** Its words live in the app's table under `plugin.<id>.` (i18n/index.ts), so a plugin's keys are relative to that. */
export function usePluginSdk(id: string): PluginSdk {
  const { t, lang } = useT();
  return useMemo(
    () => ({
      id,
      t: (key: string, vars?: SdkVars) => t(`plugin.${id}.${key}`, vars),
      api: pluginApi(id),
      /* The app's own rule (lib/time.ts), bound to the app's words: a plugin has no time words of its own. */
      time: {
        ago: (iso, now) => (iso ? formatAgo(t, iso, { sentence: true, now, lang }) : ""),
        moment: (iso, now) => (iso ? formatMoment(iso, { now, lang }) : ""),
        future: (iso, now) => (iso ? formatFuture(t, iso, { sentence: true, now, lang }) : ""),
      },
    }),
    [id, t, lang],
  );
}
