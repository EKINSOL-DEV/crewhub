/* CL-610.11: the crumbs of the settings pages that have a way back, written once (the pages only hand them to `Crumbs`): "Settings / Projects / Acme Cards", "Settings / Agents / cards-lead". */
import type { useT } from "../../i18n";
import type { Crumb } from "../Crumbs";

type T = ReturnType<typeof useT>["t"];

const SETTINGS = "/settings";
const PROJECTS = "/settings/projects";

/** One project's settings pages; the name may not be loaded yet (the slug stands in). */
export const projectCrumbs = (t: T, slug: string, name: string | undefined): Crumb[] => [
  { label: t("settings.title"), to: SETTINGS },
  { label: t("settings.section.projects"), to: PROJECTS },
  { label: name ?? slug },
];

/** The new-project wizard. */
export const newProjectCrumbs = (t: T): Crumb[] => [
  { label: t("settings.title"), to: SETTINGS },
  { label: t("settings.section.projects"), to: PROJECTS },
  { label: t("wizard.title") },
];

/** A ticket template or a project type, under its list (`list`: the list's path and its title). */
export const editorCrumbs = (t: T, list: { to: string; title: string }, name: string): Crumb[] => [
  { label: t("settings.title"), to: SETTINGS },
  { label: t("settings.section.projects"), to: PROJECTS },
  { label: list.title, to: list.to },
  { label: name },
];

/** One agent's page. */
export const agentCrumbs = (t: T, agentName: string | undefined, urlName: string): Crumb[] => [
  { label: t("settings.title"), to: SETTINGS },
  { label: t("settings.section.agents"), to: "/settings/agents" },
  { label: agentName ?? urlName },
];
