/* The phone dropdown of menu-tabs and menu-side (CL-197): a Button with the open item and the Menu's chevron, and the Menu list of
   links under it. A disclosure of links, not role="menu": Escape or a click outside closes it (the focus goes back to the Button),
   a click on a link or a route change closes it. */
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { Icon, type IconName } from "../Icon";
import { Button } from "../primitives";

export function CompactMenu({ kind, current, icon, label, children }: { kind: "tabs" | "side"; current: string; icon?: IconName; label: string; children: ReactNode }) {
  /* Open for the path it was opened on: a route change closes it without an effect. */
  const { pathname } = useLocation();
  const [openPath, setOpenPath] = useState<string | null>(null);
  const open = openPath === pathname;
  const setOpen = (to: boolean | ((o: boolean) => boolean)) => setOpenPath((cur) => ((typeof to === "function" ? to(cur === pathname) : to) ? pathname : null));
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) setOpenPath(null); };
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") { setOpenPath(null); button.current?.focus(); } };
    document.addEventListener("mousedown", outside);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("mousedown", outside); document.removeEventListener("keydown", escape); };
  }, [open]);
  return (
    <div ref={root} className={`menu-${kind}-compact`}>
      <Button ref={button} expanded={open} aria-controls={id} aria-label={`${label}: ${current}`} icon={icon ? <Icon name={icon} size="sm" /> : undefined} onClick={() => setOpen((o) => !o)}>
        <span>{current}</span>
        <Icon name="chevron-down" size="sm" className="menu-caret" />
      </Button>
      <ul className="menu" id={id} hidden={!open}>{children}</ul>
    </div>
  );
}
