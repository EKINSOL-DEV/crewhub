/* CL-474 slice 4: whether the phone's chat screen is open. The screen (components/bubbles/Bubbles, `screen`) says so; the menu-bar's Chat item reads it to
   show itself as the open destination. A tiny store, not a route: the chat is the bubbles state the dock uses, drawn as one full screen over the page. */
import { useSyncExternalStore } from "react";

let open = false;
const listeners = new Set<() => void>();

export function setPhoneChatOpen(next: boolean): void {
  if (open === next) return;
  open = next;
  listeners.forEach((l) => l());
}

export function usePhoneChatOpen(): boolean {
  return useSyncExternalStore((cb) => { listeners.add(cb); return () => { listeners.delete(cb); }; }, () => open, () => false);
}
