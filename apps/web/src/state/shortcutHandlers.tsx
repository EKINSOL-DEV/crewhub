/* Page-level shortcut handlers (`r`, `s`, `a` on a ticket): a page registers what a key does there, and the shortcut
   host calls it. No page registered = the key does nothing, so the same registry works on every route. */
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

export type HandlerId = "reply" | "status" | "assignee" | "edit";
type Handlers = Map<HandlerId, () => void>;

const Ctx = createContext<Handlers | null>(null);

export function ShortcutHandlersProvider({ children }: { children: ReactNode }) {
  const [map] = useState<Handlers>(() => new Map());
  return <Ctx.Provider value={map}>{children}</Ctx.Provider>;
}

export function useHandlers(): Handlers {
  return useContext(Ctx) ?? new Map();
}

/** Registers `fn` for `id` while the calling component is mounted (re-registered when `fn` changes). */
export function useShortcutHandler(id: HandlerId, fn: () => void) {
  const map = useContext(Ctx);
  useEffect(() => {
    if (!map) return;
    map.set(id, fn);
    return () => {
      if (map.get(id) === fn) map.delete(id);
    };
  }, [map, id, fn]);
}
