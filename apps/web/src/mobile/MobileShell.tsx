/* CL-474 slice 1: the phone's chrome. Under 40rem the app is an app bar on top, the page in the middle (today's page, unchanged) and a menu-bar of
   the app's destinations at the bottom: Home, Projects, Chat, Team, More. There is no sidebar drawer here. Same routes, same hooks, same API.
   AppShell is ONE component for both layouts: the page (`<div className="main">` with the notices and the Outlet) sits in the same place of the React
   tree whether the width is under or over 40rem, so turning a phone never remounts it and no draft is lost. Only the chrome around it differs:
   these two pieces are what it renders instead of the sidebar, the scrim and the top bar. */
import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { flushSync } from "react-dom";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import { useSidebarPrefs } from "../api/me";
import { useProjects } from "../api/projects";
import { openChat } from "../components/bubbles/queries";
import { chatCanOpen, useBubblesData, useBubblesFeature } from "../api/dm";
import { Bubbles } from "../components/bubbles/Bubbles";
import { Icon, type IconName } from "../components/Icon";
import { NotificationsBell } from "../components/NotificationsBell";
import { TopbarSearch } from "../components/TopbarSearch";
import { Button, Menu, type MenuItem } from "../components/primitives";
import { countLabel, useWaitingCount } from "../api/dashboard";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { usePhoneChatOpen } from "./chatState";
import { useHeldBars } from "./heldBars";
import { buildLists } from "../state/sidebarOrder";
import { useAppBarSpec } from "./appbar";
import { useBrand } from "../state/brand";
import { isLiveLead } from "../api/types";
import "./appbar.css";
import "./mobile.css";

/* The destinations that are a page of their own: the app bar shows no back arrow on them. */
const ROOTS = new Set(["/", "/waiting", "/team"]);

/* The app bar's name for the page: the pages keep their own headings; this is the one line a person reads first. */
function useTitle(pathname: string): string {
  const { t } = useT();
  const slug = /^\/p\/([^/]+)/.exec(pathname)?.[1];
  const projects = useProjects(!!slug);
  const ref = /^\/t\/([^/]+)/.exec(pathname)?.[1];
  if (ref) return decodeURIComponent(ref).toUpperCase();
  if (slug) return projects.data?.projects.find((p) => p.slug === slug)?.name ?? slug;
  if (pathname.startsWith("/settings")) return t("nav.settings");
  if (pathname === "/waiting") return t("nav.waiting");
  if (pathname === "/team") return t("nav.team");
  if (pathname === "/new") return t("topbar.newTicket");
  return t("app.name");
}

type Sheet = { at: { x: number; y: number } } | null;

/* The app bar: back, the page's name and its action. A phone view names itself and sets its own action with useAppBar (appbar.tsx); without one the name is the
   route's and the action is New ticket. On Home (the one page with no back arrow that is a destination of its own) the actions are search and the bell. */
export function MobileAppBar() {
  const { t } = useT();
  const location = useLocation();
  const navigate = useNavigate();
  const spec = useAppBarSpec();
  const routeTitle = useTitle(location.pathname);
  const { subtitle, markStyle } = useBrand();
  const named = !spec?.title && routeTitle === t("app.name"); // CL-582: where the bar says "crewhub" it also says which crewhub (the circle and the subtitle)
  const home = location.pathname === "/";
  const project = /^\/p\/([^/]+)/.exec(location.pathname)?.[1];
  /* The search is open for exactly one history entry of Home (the drawer's rule in AppShell): leaving Home, or coming back to it, changes location.key and closes it. */
  const [searchKey, setSearchKey] = useState<string | null>(null);
  if (!home && searchKey !== null) setSearchKey(null); // leaving Home forgets it: the browser's Back restores Home's old location.key, which must not reopen the box
  const searching = home && searchKey === location.key;
  const searchButton = useRef<HTMLButtonElement>(null);
  const wasSearching = useRef(false);
  const openSearch = () => {
    flushSync(() => setSearchKey(location.key)); // the box is on screen before it is focused
    document.getElementById("q")?.focus();
  };
  /* Closing (Escape, the close button) gives the focus back to the search button. */
  useEffect(() => {
    if (wasSearching.current && !searching) searchButton.current?.focus();
    wasSearching.current = searching;
  }, [searching]);
  const openRef = useRef(openSearch);
  useEffect(() => { openRef.current = openSearch; });
  useEffect(() => {
    const open = () => { if (home) openRef.current(); }; // the "/" shortcut
    window.addEventListener("chl:open-search", open);
    return () => window.removeEventListener("chl:open-search", open);
  }, [home]);
  const back = () => void (location.key === "default" ? navigate("/") : navigate(-1));
  if (searching)
    return (
      <header className="appbar">
        <form className="appbar-search" role="search" onSubmit={(e) => e.preventDefault()}>
          <TopbarSearch wide onClose={() => setSearchKey(null)} />
          <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" />} aria-label={t("topbar.searchClose")} onClick={() => setSearchKey(null)} />
        </form>
      </header>
    );
  return (
    <header className="appbar">
      {ROOTS.has(location.pathname) ? null : <Button variant="ghost" size="sm" iconOnly icon={<Icon name="arrow-left" />} aria-label={t("mobile.back")} onClick={back} />}
      <h1 className={named ? "appbar-title appbar-brand" : "appbar-title"}>
        {named ? (
          <>
            <span className="brand-mark" aria-hidden="true" style={markStyle} />
            <span>{routeTitle}{subtitle ? <small data-testid="brand-subtitle">{subtitle}</small> : null}</span>
          </>
        ) : (spec?.title ?? routeTitle)}
      </h1>
      {spec?.action ?? (home ? (
        <>
          <Button ref={searchButton} variant="ghost" size="sm" iconOnly icon={<Icon name="search" />} aria-label={t("topbar.searchOpen")} onClick={openSearch} />
          <NotificationsBell />
        </>
      ) : location.pathname === "/new" ? null : <Button variant="primary" size="sm" iconOnly to={project ? `/new?project=${project}` : "/new"} icon={<Icon name="plus" />} aria-label={t("topbar.newTicket")} />)}
    </header>
  );
}

/* The menu-bar (More is the /settings index: a page of its own), the projects list it opens and the chat's own windows. */
export function MobileBottom() {
  const { t } = useT();
  const location = useLocation();
  const navigate = useNavigate();
  const { isAdmin } = useSession();
  const waiting = useWaitingCount();
  const [sheet, setSheet] = useState<Sheet>(null);
  const opener = useRef<HTMLElement | null>(null);
  const bar = useRef<HTMLElement>(null);
  useHeldBars(bar);
  const path = location.pathname;

  const projects = useProjects();
  const prefs = useSidebarPrefs();
  const lists = useMemo(() => buildLists(projects.data?.projects ?? [], prefs.data?.items ?? []), [projects.data, prefs.data]);
  const projectItems: MenuItem[] = [...lists.favorites, ...lists.others, ...(lists.inbox ? [lists.inbox] : [])].map((p) => ({ label: p.name, onSelect: () => void navigate(`/p/${p.slug}`) }));

  /* Chat: for now the existing chat opens (slice 4 makes it a full screen). The first pinned lead, else the first lead; the bar shows the item only
     when the chat feature is on for this person, the same rule as the desktop dock. */
  const feature = useBubblesFeature(isAdmin);
  const { pins, agents } = useBubblesData();
  const leads = (agents.data?.agents ?? []).filter((a) => isLiveLead(a));
  const pinned = pins.data?.pinnedAgentIds ?? [];
  const chatAgent = leads.find((a) => pinned.includes(a.id)) ?? leads[0];
  const chatOpen = usePhoneChatOpen();
  const chatOn = chatCanOpen(isAdmin, feature.data, chatAgent);

  const openProjects = (e: MouseEvent<HTMLElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    opener.current = e.currentTarget;
    setSheet({ at: { x: r.left + r.width / 2, y: r.top } });
  };
  /* A list closed with Escape gives the focus back to the item that opened it (the desktop menus do the same). */
  const closeSheet = (refocus: boolean) => {
    setSheet(null);
    if (refocus && opener.current?.isConnected) opener.current.focus();
  };
  const here = (on: boolean) => (on ? "page" : undefined);
  const dest = (to: string, icon: IconName, label: string, count?: number) => (
    <NavLink className="menu-bar-item" to={to} end={to === "/"} aria-describedby={count ? "bar-waiting" : undefined}>
      <Icon name={icon} />
      {label}
      {count ? <span className="menu-bar-badge" data-testid="menu-waiting-count" aria-hidden="true">{countLabel(count)}</span> : null}
    </NavLink>
  );
  return (
    <>
      <nav ref={bar} className="menu-bar" aria-label={t("nav.app")} data-chat={chatOpen ? "" : undefined}>
        {dest("/", "home", t("mobile.home"), waiting)}
        <button type="button" className="menu-bar-item" aria-haspopup="menu" aria-expanded={sheet !== null} aria-current={here(path.startsWith("/p/"))} onClick={openProjects}><Icon name="folder" />{t("nav.projects")}</button>
        {chatOn ? <button type="button" className="menu-bar-item" data-chat-item="" aria-current={chatOpen ? "page" : undefined} onClick={() => openChat(chatAgent.id)}><Icon name="inbox" />{t("mobile.chat")}</button> : null}
        {dest("/team", "users", t("nav.team"))}
        <Link className="menu-bar-item" to="/settings" aria-current={here(path.startsWith("/settings") || path === "/waiting")}><Icon name="more" />{t("mobile.more")}</Link>
      </nav>
      {waiting > 0 ? <span id="bar-waiting" className="sr-only">{t("nav.waitingCount", { n: waiting })}</span> : null}
      {/* The chat's own windows live here; its Chats menu is the bar's Chat item now (slice 4 replaces both). */}
      <Bubbles narrow bare />
      <Menu trigger="context" at={sheet?.at ?? null} onClose={closeSheet} items={projectItems} name={t("nav.projects")} />
    </>
  );
}
