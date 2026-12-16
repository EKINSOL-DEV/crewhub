/* menu-side (CL-197): a section's own pages beside its content, in groups; below 40rem of the host one dropdown above the content.
   One route per item: the first item of a section is its index route (`end`). */
import { useId } from "react";
import { NavLink, Outlet, useLocation, matchPath, parsePath } from "react-router-dom";
import { CompactMenu } from "./CompactMenu";

export interface SideItem {
  key: string;
  label: string;
  to: string;
  /** The section's first item lives at the section's own path, so it matches that path only. */
  end?: boolean;
}
export interface SideGroup {
  key: string;
  label: string;
  items: readonly SideItem[];
}

export function SideMenu({ groups, label }: { groups: readonly SideGroup[]; label: string }) {
  const { pathname } = useLocation();
  const base = useId();
  const all = groups.flatMap((g) => g.items);
  const open = all.find((i) => matchPath({ path: parsePath(i.to).pathname ?? "", end: i.end ?? false }, pathname)) ?? all[0];
  return (
    <nav className="menu-side" aria-label={label}>
      {groups.map((g) => (
        <div key={g.key} className="menu-side-group" role="group" aria-labelledby={`${base}-${g.key}`}>
          <div className="menu-label" id={`${base}-${g.key}`}>{g.label}</div>
          <ul className="nav">
            {g.items.map((i) => (
              <li key={i.key}>
                <NavLink className="nav-item" to={i.to} end={i.end}>
                  <span className="nav-text">{i.label}</span>
                </NavLink>
              </li>
            ))}
          </ul>
        </div>
      ))}
      {open ? (
        <CompactMenu kind="side" current={open.label} label={label}>
          {groups.map((g) => (
            <li key={g.key} className="menu-group-wrap">
              <div className="menu-group" role="group" aria-labelledby={`${base}-${g.key}-m`}>
                <div className="menu-label" id={`${base}-${g.key}-m`}>{g.label}</div>
                <ul className="menu-group-rows">
                  {g.items.map((i) => (
                    <li key={i.key}>
                      <NavLink className="menu-item" to={i.to} end={i.end}>
                        <span>{i.label}</span>
                      </NavLink>
                    </li>
                  ))}
                </ul>
              </div>
            </li>
          ))}
        </CompactMenu>
      ) : null}
    </nav>
  );
}

/** The route element of a section with a side menu: the menu and the item's page (the child route) beside it. */
export function SideLayout({ groups, label, testId, context }: { groups: readonly SideGroup[]; label: string; testId?: string; context?: unknown }) {
  return (
    <div className="menu-side-host" data-testid={testId}>
      <div className="menu-side-layout">
        <SideMenu groups={groups} label={label} />
        <div className="menu-side-main">
          <Outlet context={context} />
        </div>
      </div>
    </div>
  );
}
