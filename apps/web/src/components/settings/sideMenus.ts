/* The side menu of each Settings section that has one (CL-197): groups of items, one route per item. A section with one card has none.
   The items of Agents live under /settings/agents/section/…: an agent's own page is /settings/agents/<name>, and a name can be any of the item names.
   The first item of a section is at the section's own path (`end`), so every old link still lands on a page. Labels are i18n keys. */
import type { SideGroup } from "../nav/SideMenu";

export interface SideGroupDef {
  key: string;
  label: string;
  /* `appLabel`: the label inside the desktop app; `browserOnly`: not in the desktop app's menu (CL-453: the browser's own notification steps). */
  items: readonly { key: string; label: string; to: string; end?: boolean; ownerOnly?: boolean; adminOnly?: boolean; appLabel?: string; browserOnly?: boolean }[];
}

export const PROFILE_SIDE: readonly SideGroupDef[] = [
  { key: "account", label: "settings.side.account", items: [
    { key: "profile", label: "settings.side.profile", to: "/settings/profile", end: true },
    { key: "appearance", label: "settings.side.appearance", to: "/settings/profile/appearance" },
    { key: "password", label: "settings.side.password", to: "/settings/profile/password" },
    { key: "terminals", label: "settings.side.terminals", to: "/settings/profile/terminals", ownerOnly: true },
  ] },
];

export const NOTIFICATIONS_SIDE: readonly SideGroupDef[] = [
  { key: "device", label: "settings.side.device", items: [
    { key: "browser", label: "settings.side.browser", appLabel: "settings.side.app", to: "/settings/notifications", end: true },
    { key: "troubleshooting", label: "settings.side.troubleshooting", browserOnly: true, to: "/settings/notifications/troubleshooting" },
  ] },
  { key: "alerts", label: "settings.side.alerts", items: [
    { key: "types", label: "settings.side.types", to: "/settings/notifications/alerts" },
    { key: "dnd", label: "settings.side.dnd", to: "/settings/notifications/dnd" },
  ] },
];

export const AGENTS_SIDE: readonly SideGroupDef[] = [
  { key: "fleet", label: "settings.side.fleet", items: [
    { key: "agents", label: "settings.side.agents", to: "/settings/agents", end: true },
    { key: "roles", label: "settings.side.roles", to: "/settings/agents/section/roles" }, // CL-605
  ] },
  { key: "capacity", label: "settings.side.capacity", items: [
    { key: "limits", label: "settings.side.limits", to: "/settings/agents/section/limits" },
  ] },
];

/** Settings > Projects (CL-369 part 2): today's page, the project types and the ticket templates. Under /settings/projects/section/… so no project slug can clash (as Agents, CL-197). */
export const PROJECTS_SIDE: readonly SideGroupDef[] = [
  { key: "projects", label: "settings.side.projectsGroup", items: [
    { key: "projectSettings", label: "settings.side.projectSettings", to: "/settings/projects", end: true, adminOnly: true },
  ] },
  { key: "tickets", label: "settings.side.ticketsGroup", items: [
    { key: "projectTypes", label: "settings.side.projectTypes", to: "/settings/projects/section/types" },
    { key: "projectTemplates", label: "settings.side.projectTemplates", to: "/settings/projects/section/templates" },
  ] },
];

/** One project's pages (a project's slug is part of every path). The first item is the project's own path. */
export function projectSide(slug: string): readonly SideGroupDef[] {
  const base = `/settings/projects/${encodeURIComponent(slug)}`;
  return [
    { key: "project", label: "settings.side.projectGroup", items: [
      { key: "general", label: "settings.side.general", to: base, end: true },
      { key: "lead", label: "settings.side.lead", to: `${base}/lead` },
      { key: "repos", label: "settings.side.repos", to: `${base}/repos` },
      { key: "roles", label: "settings.side.projectRoles", to: `${base}/roles` },
    ] },
    { key: "work", label: "settings.side.work", items: [
      { key: "features", label: "settings.side.features", to: `${base}/features` },
      { key: "rules", label: "settings.side.rules", to: `${base}/rules` },
      { key: "labels", label: "settings.side.labels", to: `${base}/labels` },
    ] },
    { key: "records", label: "settings.side.records", items: [
      { key: "history", label: "settings.side.history", to: `${base}/history` },
      { key: "danger", label: "settings.side.danger", to: `${base}/danger` },
    ] },
  ];
}

export function translateGroups(t: (key: string) => string, defs: readonly SideGroupDef[]): SideGroup[] {
  return defs.map((g) => ({ key: g.key, label: t(g.label), items: g.items.map((i) => ({ ...i, label: t(i.label) })) }));
}
