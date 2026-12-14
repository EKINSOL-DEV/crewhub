/* The Activity tabs of the ticket page and the link that names one. Shared by the desktop page and the phone view (src/mobile). */
import type { Location } from "react-router-dom";
import type { ActivityTab } from "./Activity";

export const TABS: ActivityTab[] = ["comments", "progress", "history"];

/* `?tab=` picks the tab; a `#c-<id>` comment link means Comments. */
export function tabOf({ search, hash }: Pick<Location, "search" | "hash">): ActivityTab | null {
  const tab = new URLSearchParams(search).get("tab");
  const named = TABS.find((k) => k === tab);
  return named ?? (hash.startsWith("#c-") ? "comments" : null);
}
