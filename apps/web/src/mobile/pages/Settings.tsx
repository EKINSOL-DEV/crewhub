/* Settings on a phone (CL-474 slice 8, part a: the index and the "You" pages). /settings is ONE list of groups (the index): You (profile, appearance, password,
   terminals for the owner, the notification pages) and, below it, the admin sections (a member sees only the sections the desktop menu gives them). A row opens its
   page; the app bar names the page and has Back. The section tab bar, the repeated "Settings" header and the side menu of the You pages are not drawn here; the other
   sections keep today's pages (and their own menu) inside this layout until their slices. Same routes, same pages, same permission checks as the desktop. */
import { Outlet, Link, matchPath, useLocation } from "react-router-dom";
import { useUsers } from "../../api/users";
import { Icon, type IconName } from "../../components/Icon";
import { countLabel, useWaitingCount } from "../../api/dashboard";
import { SETTINGS_SECTIONS } from "../../components/settings/sections";
import { NOTIFICATIONS_SIDE, PROFILE_SIDE } from "../../components/settings/sideMenus";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { useToast } from "../../components/Toast";
import { NO_ACTION, useAppBar } from "../appbar";
import "../phone.css";
import "./team-phone.css"; // the reset of a button.row-stack (Help, Sign out)

const YOU_ICON: Record<string, IconName> = { profile: "user", appearance: "sun", password: "key", terminals: "terminal", browser: "bell", troubleshooting: "alert", types: "bell", dnd: "bell-off" };

/* The app bar's name for a settings page. It sits BEFORE the page in the tree, so its effect runs first and a page that sets its own bar with useAppBar (a title and an
   action, e.g. Users with Add) overrides it. CL-610.10: a settings page has no "+" unless it makes something of its own (Agents, Users, Projects, types, templates):
   the default New ticket button does not belong on Password or Appearance. */
function SettingsBar({ title }: { title: string }) {
  useAppBar({ title, action: NO_ACTION });
  return null;
}

/* The layout route of /settings on a phone: no tabs, no header; the page names itself in the app bar. */
export function SettingsLayoutPhone() {
  const { t } = useT();
  const { pathname } = useLocation();
  const { isDesktop } = useSession();
  const item = [...PROFILE_SIDE, ...NOTIFICATIONS_SIDE].flatMap((g) => g.items).find((i) => matchPath({ path: i.to, end: i.end ?? false }, pathname));
  const section = SETTINGS_SECTIONS.find((s) => pathname === s.path || pathname.startsWith(`${s.path}/`));
  const title = item ? t(isDesktop && item.appLabel ? item.appLabel : item.label) : section ? t(section.label) : t("settings.title");
  const index = pathname.replace(/\/$/, "") === "/settings";
  return (
    <>
      <SettingsBar title={title} />
      <main className={index ? undefined : "page"} data-testid="page-settings">
        <div className="settings-content"><Outlet /></div>
      </main>
    </>
  );
}

function Row({ to, icon, title, meta }: { to: string; icon: IconName; title: string; meta?: string }) {
  return (
    <li>
      <Link className="row-stack" to={to}>
        <span className="lead"><Icon name={icon} /></span>
        <span className="row-stack-title">{title}</span>
        {meta ? <span className="row-stack-meta">{meta}</span> : null}
        <span className="trail"><Icon name="chevron-right" /></span>
      </Link>
    </li>
  );
}

export function SettingsIndexPhone() {
  const { t } = useT();
  const { isAdmin, isOwner, isDesktop, logout } = useSession();
  const { toastError } = useToast();
  const waiting = useWaitingCount();
  const users = useUsers(isAdmin);
  const you = [...PROFILE_SIDE, ...NOTIFICATIONS_SIDE].flatMap((g) => g.items).filter((i) => (!i.ownerOnly || isOwner) && (!i.adminOnly || isAdmin) && !(isDesktop && i.browserOnly));
  const rest = SETTINGS_SECTIONS.filter((s) => s.key !== "profile" && s.key !== "notifications" && (isAdmin || !s.adminOnly) && (isDesktop || !s.desktopOnly));
  const n = users.data?.users.length;
  return (
    <div className="phone-page" data-testid="settings-index">
      <section aria-labelledby="settings-you">
        <div className="phone-section-head"><h2 id="settings-you">{t("mobile.settings.you")}</h2></div>
        <ul className="phone-list phone-list-index">
          {you.map((i) => <Row key={i.key} to={i.to} icon={YOU_ICON[i.key] ?? "user"} title={t(isDesktop && i.appLabel ? i.appLabel : i.label)} />)}
        </ul>
      </section>
      {rest.length > 0 ? (
        <section aria-labelledby="settings-admin">
          <div className="phone-section-head"><h2 id="settings-admin">{t(isAdmin ? "mobile.settings.admin" : "mobile.settings.workspace")}</h2></div>
          <ul className="phone-list phone-list-index">
            {rest.map((s) => <Row key={s.key} to={s.path} icon={s.icon} title={t(s.label)} meta={s.key === "users" && n !== undefined ? t(n === 1 ? "mobile.settings.person" : "mobile.settings.people", { n }) : undefined} />)}
          </ul>
        </section>
      ) : null}
      {/* what the bar's More used to list: the waiting list, the shortcut help and signing out */}
      <section aria-labelledby="settings-app">
        <div className="phone-section-head"><h2 id="settings-app">{t("mobile.settings.app")}</h2></div>
        <ul className="phone-list phone-list-index">
          <Row to="/waiting" icon="inbox" title={t("nav.waiting")} meta={waiting > 0 ? t("nav.waitingCount", { n: countLabel(waiting) }) : undefined} />
          <li><button type="button" className="row-stack" aria-haspopup="dialog" onClick={() => window.dispatchEvent(new Event("chl:open-help"))}><span className="lead"><Icon name="help" /></span><span className="row-stack-title">{t("shortcuts.helpLink")}</span><span className="trail"><Icon name="chevron-right" /></span></button></li>
          <li><button type="button" className="row-stack" onClick={() => void logout().catch(toastError)}><span className="lead"><Icon name="log-out" /></span><span className="row-stack-title">{t("nav.signOut")}</span></button></li>
        </ul>
      </section>
    </div>
  );
}
