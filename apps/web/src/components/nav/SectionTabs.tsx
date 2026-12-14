/* menu-tabs (CL-197): the top-level sections of a screen as one bar under the top bar; below 40rem of its own width one dropdown. */
import { useEffect, useRef, type RefObject } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { Icon, type IconName } from "../Icon";
import { CompactMenu } from "./CompactMenu";

export interface SectionTab {
  key: string;
  label: string;
  to: string;
  icon: IconName;
}

/* A wrapping bar can be two lines high: its real height goes to the page as `--menu-tabs-h` (the kit's own name for it; 3.75rem when unset), so the section's
   sticky side menu (`.menu-side`) sticks below the bar and not under it. The same way the project bar gives `--menu-tabs-stack-h` (ProjectHeader). */
function useBarHeight(bar: RefObject<HTMLElement | null>, on: boolean) {
  useEffect(() => {
    const box = bar.current;
    const page = box?.parentElement;
    if (!on || !box || !page) return;
    const set = () => page.style.setProperty("--menu-tabs-h", `${box.offsetHeight}px`);
    set();
    const ro = new ResizeObserver(set);
    ro.observe(box);
    return () => { ro.disconnect(); page.style.removeProperty("--menu-tabs-h"); };
  }, [bar, on]);
}

/** `wrap` (the kit's `menu-tabs-wrap`): the row wraps to a second line when the tabs do not fit, instead of scrolling sideways. */
export function SectionTabs({ tabs, label, testId, wrap = false }: { tabs: readonly SectionTab[]; label: string; testId?: string; wrap?: boolean }) {
  const { pathname } = useLocation();
  const open = tabs.find((x) => pathname === x.to || pathname.startsWith(`${x.to}/`)) ?? tabs[0];
  const bar = useRef<HTMLElement>(null);
  useBarHeight(bar, wrap);
  return (
    <nav ref={bar} className={wrap ? "menu-tabs menu-tabs-wrap" : "menu-tabs"} aria-label={label} data-testid={testId}>
      <ul className="menu-tabs-list">
        {tabs.map((x) => (
          <li key={x.key}>
            <NavLink className="menu-tab" to={x.to}>
              <Icon name={x.icon} size="sm" />
              <span>{x.label}</span>
            </NavLink>
          </li>
        ))}
      </ul>
      {open ? (
        <CompactMenu kind="tabs" current={open.label} icon={open.icon} label={label}>
          {tabs.map((x) => (
            <li key={x.key}>
              <NavLink className="menu-item" to={x.to}>
                <Icon name={x.icon} size="sm" />
                <span>{x.label}</span>
              </NavLink>
            </li>
          ))}
        </CompactMenu>
      ) : null}
    </nav>
  );
}
