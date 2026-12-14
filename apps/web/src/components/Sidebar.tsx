/* Sidebar: brand, workspace links, projects (ProjectNav) and the signed-in user. */
import { Link, NavLink } from "react-router-dom";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { Avatar } from "./Avatar";
import { Icon, type IconName } from "./Icon";
import { countLabel, useWaitingCount } from "../api/dashboard";
import { GettingStartedCard } from "./guided/GettingStartedCard";
import { ProjectNav } from "./sidebar/ProjectNav";
import { useBrand } from "../state/brand";

/* `count` (CL-134, "Waiting on you"): a badge after the label. The link's name stays the label; the number is its description
   (a sibling `sr-only`, so it never changes the accessible name specs and shortcuts look for). */
function NavItem({ to, icon, label, end, count }: { to: string; icon: IconName; label: string; end?: boolean; count?: number }) {
  const { t } = useT();
  const descId = count ? `nav-desc-${to.replace(/\W/g, "") || "home"}` : undefined;
  return (
    <li>
      <NavLink className="nav-item" to={to} end={end} aria-describedby={descId}>
        <Icon name={icon} />
        <span className="nav-text">{label}</span>
        {count ? (
          <>
            <span className="badge badge-accent nav-count" data-testid="nav-waiting-count" aria-hidden="true">
              {countLabel(count)}
            </span>
            <span className="nav-pip" aria-hidden="true" />
          </>
        ) : null}
      </NavLink>
      {count ? (
        <span id={descId} className="sr-only">
          {t("nav.waitingCount", { n: count })}
        </span>
      ) : null}
    </li>
  );
}

/* CL-520: `minimised` folds the menu to icons and marks (kit variant `data-minimised`). */
export function Sidebar({ onHelp, minimised, onToggleMinimised }: { onHelp: () => void; minimised: boolean; onToggleMinimised: () => void }) {
  const { t } = useT();
  const { principal } = useSession();
  const waiting = useWaitingCount();
  const { subtitle, markStyle } = useBrand();
  if (!principal) return null;
  return (
    <aside className="sidebar" id="sidebar" aria-label={t("nav.main")} data-minimised={minimised ? "" : undefined}>
      <Link className="sidebar-brand" to="/">
        <span className="brand-mark" aria-hidden="true" style={markStyle} />
        <span className="sidebar-brand-name">
          {t("app.name")}
          {subtitle ? <span className="brand-sub" data-testid="brand-subtitle">{subtitle}</span> : null}
        </span>
      </Link>
      <nav className="sidebar-section" aria-label={t("nav.workspace")}>
        <ul className="nav">
          <NavItem to="/" icon="home" label={t("nav.dashboard")} end />
          <NavItem to="/waiting" icon="inbox" label={t("nav.waiting")} count={waiting} />
          <NavItem to="/team" icon="users" label={t("nav.team")} />
        </ul>
      </nav>
      <GettingStartedCard layout="side" />
      <ProjectNav />
      <div className="sidebar-help">
        <ul className="nav">
          <li>
            <button type="button" className="nav-item" aria-haspopup="dialog" title={t("shortcuts.helpLinkTitle")} data-testid="help-link" onClick={onHelp}>
              <Icon name="help" />
              <span className="nav-text">{t("shortcuts.helpLink")}</span>
              <span className="nav-kbd" aria-hidden="true">?</span>
            </button>
          </li>
        </ul>
      </div>
      <div className="sidebar-foot">
        <ul className="nav nav-bar">
          <li>
            <Link className="nav-item" to="/settings/profile" title={t("nav.profile")}>
              <Avatar kind={principal.kind} name={principal.displayName} />
              <span className="nav-text">
                <span className="actor-name">{principal.displayName}</span>{" "}
                {principal.role ? <span className="subtle text-xs">{t(`role.${principal.role}`)}</span> : null}
              </span>
            </Link>
          </li>
          <li>
            <Link className="nav-item" to="/settings" data-icon-only title={t("nav.settings")}>
              <Icon name="settings" />
              <span className="nav-text">{t("nav.settings")}</span>
            </Link>
          </li>
        <li>
          <button
            type="button"
            className="nav-item"
            data-icon-only
            data-testid="sidebar-fold"
            aria-controls="sidebar"
            aria-expanded={!minimised}
            title={t(minimised ? "nav.expand" : "nav.minimise")}
            onClick={onToggleMinimised}
          >
            <Icon name={minimised ? "chevrons-right" : "chevrons-left"} />
            <span className="nav-text">{t(minimised ? "nav.expand" : "nav.minimise")}</span>
          </button>
        </li>
        </ul>
      </div>
    </aside>
  );
}
