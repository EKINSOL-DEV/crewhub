/* The phone app bar's hook for pages (CL-474). A phone view names itself and puts its one action in the bar with
     useAppBar({ title, action })
   `title` (a string or a node, e.g. <>Waiting<small>2 tickets</small></>) replaces the route's default name; `action` replaces the default New ticket button
   (one icon Button, or two). Both are read by MobileAppBar and dropped when the view unmounts. They are effect dependencies: pass strings or useMemo'd nodes,
   a new element on every render would set the bar on every render. The provider is mounted once by AppShell, in both layouts, so the page tree never changes. */
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export interface AppBarSpec {
  title?: ReactNode;
  action?: ReactNode;
}
/** An app bar action that is nothing: `action: undefined` would mean the default New ticket button. One element for every page, so it is a stable effect dependency. */
export const NO_ACTION: ReactNode = <></>;

/** A page's own action, or none: for a page whose own "+" is only for some people (an admin's Add user). Without it the others would get the default New ticket button there. */
export function ownAction(action: ReactNode | undefined): ReactNode {
  return action ?? NO_ACTION;
}

const Context = createContext<{ spec: AppBarSpec | null; set: (spec: AppBarSpec | null) => void }>({ spec: null, set: () => undefined });

export function AppBarProvider({ children }: { children: ReactNode }) {
  const [spec, set] = useState<AppBarSpec | null>(null);
  const value = useMemo(() => ({ spec, set }), [spec]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}

export const useAppBarSpec = (): AppBarSpec | null => useContext(Context).spec;

export function useAppBar({ title, action }: AppBarSpec): void {
  const { set } = useContext(Context);
  useEffect(() => {
    set({ title, action });
    return () => set(null);
  }, [set, title, action]);
}
