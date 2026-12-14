/* Sidebar order (CL-16): the stored list plus the projects it does not know yet become three parts, and every edit
   turns them back into the one list the server keeps (favourites first, then the rest; the Inbox is never stored). */
import type { ProjectOut, SidebarItem } from "../api/types";

export const INBOX_SLUG = "inbox";

export interface SidebarLists {
  favorites: ProjectOut[];
  others: ProjectOut[];
  inbox: ProjectOut | null;
}

export function buildLists(projects: readonly ProjectOut[], stored: readonly SidebarItem[]): SidebarLists {
  const byId = new Map(projects.filter((p) => p.slug !== INBOX_SLUG).map((p) => [p.id, p]));
  const favorite = new Set<string>();
  const ordered: ProjectOut[] = [];
  for (const item of stored) {
    const project = byId.get(item.projectId);
    if (!project) continue;
    byId.delete(item.projectId);
    ordered.push(project);
    if (item.favorite) favorite.add(project.id);
  }
  ordered.push(...byId.values()); // new projects go to the end, in the server's default order
  return {
    favorites: ordered.filter((p) => favorite.has(p.id)),
    others: ordered.filter((p) => !favorite.has(p.id)),
    inbox: projects.find((p) => p.slug === INBOX_SLUG) ?? null,
  };
}

export function toItems(lists: Pick<SidebarLists, "favorites" | "others">): SidebarItem[] {
  return [
    ...lists.favorites.map((p) => ({ projectId: p.id, favorite: true })),
    ...lists.others.map((p) => ({ projectId: p.id, favorite: false })),
  ];
}

export type Group = "favorites" | "others";

/** Moves one project inside its group by `by` places (clamped); returns the same lists when nothing changes. */
export function move(lists: SidebarLists, group: Group, id: string, by: number): SidebarLists {
  const list = lists[group];
  const from = list.findIndex((p) => p.id === id);
  if (from < 0) return lists;
  const to = Math.max(0, Math.min(list.length - 1, from + by));
  if (to === from) return lists;
  const next = list.slice();
  next.splice(to, 0, ...next.splice(from, 1));
  return { ...lists, [group]: next };
}

/** Puts a project into or out of the favourites. It lands at the end of the favourites, or at the top of the rest. */
export function setFavorite(lists: SidebarLists, id: string, on: boolean): SidebarLists {
  const from = on ? lists.others : lists.favorites;
  const project = from.find((p) => p.id === id);
  if (!project) return lists;
  return on
    ? { ...lists, favorites: [...lists.favorites, project], others: lists.others.filter((p) => p.id !== id) }
    : { ...lists, favorites: lists.favorites.filter((p) => p.id !== id), others: [project, ...lists.others] };
}
