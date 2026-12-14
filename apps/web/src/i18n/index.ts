/* i18n (PLAN §9): flat dot keys, {var} interpolation, fallback en -> key. Each area owns i18n/en/<area>.ts;
   every file in en/ is merged here, so a later task adds its area without touching this file.
   A key defined in two areas is a bug: mergeAreas throws and the vitest checks it. `nl` later = an nl/ folder. */
import { createContext, useCallback, useContext } from "react";

export type Lang = "en";
export type Table = Record<string, string>;
export type Vars = Record<string, string | number>;

export function findDuplicates(areas: Record<string, Table>): string[] {
  const seen = new Map<string, string>();
  const dups: string[] = [];
  for (const [area, table] of Object.entries(areas)) {
    for (const key of Object.keys(table)) {
      const owner = seen.get(key);
      if (owner !== undefined) dups.push(`${key} (${owner}, ${area})`);
      else seen.set(key, area);
    }
  }
  return dups;
}

export function mergeAreas(areas: Record<string, Table>): Table {
  const dups = findDuplicates(areas);
  if (dups.length > 0) throw new Error(`duplicate i18n keys: ${dups.join(", ")}`);
  return Object.assign({}, ...Object.values(areas)) as Table;
}

const modules = import.meta.glob<{ default: Table }>("./en/*.ts", { eager: true });
export const EN_AREAS: Record<string, Table> = Object.fromEntries(
  Object.entries(modules).map(([path, m]) => [path.replace(/^\.\/en\/|\.ts$/g, ""), m.default]),
);

/* CL-259: a plugin's own words (plugins/<id>/i18n/en.json) join under `plugin.<id>.`, so two plugins never collide. */
const pluginFiles = import.meta.glob<Table>("@plugins/*/i18n/en.json", { eager: true, import: "default" });
export const PLUGIN_EN: Table = Object.fromEntries(
  Object.entries(pluginFiles).flatMap(([path, table]) => {
    const id = /\/plugins\/([^/]+)\/i18n\/en\.json$/.exec(path)?.[1] ?? "";
    return Object.entries(table).map(([key, text]) => [`plugin.${id}.${key}`, text]);
  }),
);

export const I18N: Record<Lang, Table> = { en: { ...mergeAreas(EN_AREAS), ...PLUGIN_EN } };
export const LANGS: Lang[] = ["en"];

export function translate(lang: Lang, key: string, vars?: Vars): string {
  let s = (I18N[lang] ?? I18N.en)[key] ?? I18N.en[key] ?? key;
  if (vars) for (const k of Object.keys(vars)) s = s.split(`{${k}}`).join(String(vars[k]));
  return s;
}

export const LangContext = createContext<Lang>("en");

export function useT() {
  const lang = useContext(LangContext);
  const t = useCallback((key: string, vars?: Vars) => translate(lang, key, vars), [lang]);
  return { t, lang };
}
