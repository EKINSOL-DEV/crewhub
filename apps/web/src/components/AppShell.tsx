/* App shell: sidebar + top bar + main for every route except /login. Signed-out visitors go to /login and come
   back afterwards. Below 40rem the app is the phone shell (src/mobile), which has no sidebar. */
import { RestrictedRequests } from "../intake/IntakePage";
import { RestrictedNotices } from "./RestrictedNotices";
import { Checklist } from "./tutorial/Checklist";
import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { keys } from "../api/keys";
import { flushSync } from "react-dom";
import { Navigate, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useT } from "../i18n";
import { useLiveStatus, useRetryStream } from "../state/events";
import { setNavigator } from "../state/nav";
import { useSession } from "../state/session";
import { useTheme } from "../state/theme";
import { Icon, type IconName } from "./Icon";
import { OwnerApproval } from "./ownerlogin/OwnerApproval";
import { useToast } from "./Toast";
import { DatabaseFileNotice } from "./DatabaseFileNotice";
import { DiskLowNotice } from "./DiskLowNotice";
import { LateNotice } from "./LateNotice";
import { NeedsLoginNotice } from "./NeedsLoginNotice";
import { NudgesNotice } from "./NudgesNotice";
import { PostmanNotice } from "./PostmanNotice";
import "./needsLogin.css";
import { Bubbles } from "./bubbles/Bubbles";
import { NotificationsBell } from "./NotificationsBell";
import { Sidebar } from "./Sidebar";
import { HelpDialog } from "./help/HelpDialog";
import { ShortcutHost } from "./help/ShortcutHost";
import { ShortcutHandlersProvider } from "../state/shortcutHandlers";
import { MOBILE, PHONE, useMedia } from "../state/media";
import { useSecondTap } from "../state/secondTap";
import { useSidebarFold } from "../state/sidebarFold";
import { AppBarProvider } from "../mobile/appbar";
import { MobileAppBar, MobileBottom } from "../mobile/MobileShell";
import { Button, Card } from "./primitives";
import { TopbarSearch } from "./TopbarSearch";

const NARROW = "(max-width: 899px)";
const useNarrow = () => useMedia(NARROW);

const RESTRICTED_RECHECK_MS = 60_000;

const THEME_ICON: Record<string, IconName> = { system: "monitor", light: "sun", dark: "moon" };

export function AppShell() {
  const { t } = useT();
  const { status, principal, retry, logout } = useSession();
  const { toastError } = useToast();
  const limited = useLiveStatus() === "limited";
  const retryStream = useRetryStream();
  const { theme, cycle } = useTheme();
  const location = useLocation();
  const narrow = useNarrow();
  const phone = useMedia(PHONE);
  const { minimised, toggle: toggleMinimised } = useSidebarFold();
  const mobile = useMedia(MOBILE);
  const navigate = useNavigate();
  /* A click on a browser notification navigates from outside React (state/nav.ts). */
  useEffect(() => {
    setNavigator((to) => void navigate(to));
    return () => setNavigator(null);
  }, [navigate]);
  const [helpOpen, setHelpOpen] = useState(false);
  useSecondTap();
  /* CL-474: the phone's settings index opens the help through this event, so the app has one HelpDialog (below). */
  useEffect(() => {
    const open = () => setHelpOpen(true);
    window.addEventListener("chl:open-help", open);
    return () => window.removeEventListener("chl:open-help", open);
  }, []);
  /* A phone shows the search over the whole top bar, opened by its icon (or by the "/" shortcut). */
  const [searchOpen, setSearchOpen] = useState(false);
  const searchOpenRef = useRef<HTMLButtonElement>(null);
  const wasSearchOpen = useRef(false);
  /* Closing the overlay (its button, Escape, opening a ticket from it) gives the focus back to the button that opened it. */
  useEffect(() => {
    if (wasSearchOpen.current && !searchOpen) searchOpenRef.current?.focus();
    wasSearchOpen.current = searchOpen;
  }, [searchOpen]);
  /* A wider window has no overlay. */
  useEffect(() => {
    if (!phone) setSearchOpen(false);
  }, [phone]);
  useEffect(() => {
    const open = () => {
      flushSync(() => setSearchOpen(true)); // the box is on screen before it is focused
      document.getElementById("q")?.focus();
    };
    window.addEventListener("chl:open-search", open);
    return () => window.removeEventListener("chl:open-search", open);
  }, []);
  /* CL-853 S3: a restricted session has no stream and no poll, so who is signed in is read again every minute and when the
     window gets the focus: a person converted back leaves the restricted page without a reload. */
  const restricted = principal?.restricted === true;
  const qc = useQueryClient();
  useEffect(() => {
    if (!restricted) return;
    const again = () => void qc.invalidateQueries({ queryKey: keys.me });
    const timer = setInterval(again, RESTRICTED_RECHECK_MS);
    window.addEventListener("focus", again);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", again);
    };
  }, [restricted, qc]);
  if (status === "loading") return <div className="boot" role="status">{t("common.loading")}</div>;
  if (status === "error")
    return (
      <div className="boot" role="alert">
        <div className="empty">
          <h1 className="empty-title">{t("shell.unreachable.title")}</h1>
          <p className="empty-text">{t("shell.unreachable.text")}</p>
          <Button variant="primary" size="sm" onClick={retry}>{t("shell.unreachable.retry")}</Button>
        </div>
      </div>
    );
  if (!principal) return <Navigate to="/login" replace state={{ from: location.pathname + location.search + location.hash }} />;
  /* Restricted people never reach an ordinary page. They can sign out and, when explicitly
     provisioned, use their own requests for projects returned by the host. */
  if (principal.restricted) {
    const signOut = () => void logout().then(() => navigate("/login", { replace: true })).catch(toastError);
    const fallback = (
      <div className="boot" data-testid="restricted-page">
        <div className="empty">
          <h1 className="empty-title">{t("shell.restricted.title")}</h1>
          <p className="empty-text">{t("shell.restricted.text")}</p>
          <Button size="sm" onClick={signOut}>{t("shell.restricted.signOut")}</Button>
        </div>
      </div>
    );
    return <>
      <RestrictedNotices navigate={navigate} />
      <RestrictedRequests fallback={fallback} signOut={signOut} navigate={navigate} />
    </>;
  }

  const project = /^\/p\/([^/]+)/.exec(location.pathname)?.[1];
  const themeLabel = t(`theme.${theme}`);
  return (
    <ShortcutHandlersProvider>
    <AppBarProvider>
    {/* CL-474: ONE tree for both layouts. The page (the main element, its notices and the Outlet) is the same child at the same place whether the
        width is under or over 40rem, so crossing 40rem (turning a phone) never remounts it and no draft is lost; only the chrome around it differs. */}
    <div className={mobile ? "phone-shell" : "app"} data-minimised={!mobile && minimised ? "" : undefined}>
      <ShortcutHost openHelp={() => setHelpOpen(true)} />
      <a className="skip-link" href="#main">{t("common.skipToContent")}</a>
      {mobile ? null : <Sidebar minimised={minimised} onToggleMinimised={toggleMinimised} onHelp={() => setHelpOpen(true)} />}
      {mobile ? <MobileAppBar /> : (
        <header className="topbar">
          <form className="topbar-search" role="search" data-open={searchOpen ? "" : undefined} onSubmit={(e) => e.preventDefault()}>
            <Icon name="search" size="sm" />
            <TopbarSearch wide={phone} onClose={() => setSearchOpen(false)} />
            <Button className="topbar-search-close" variant="ghost" size="sm" iconOnly icon={<Icon name="x" />} aria-label={t("topbar.searchClose")} onClick={() => setSearchOpen(false)} />
          </form>
          <div className="topbar-actions" inert={searchOpen}>
            <Button ref={searchOpenRef} className="topbar-search-open" variant="ghost" size="sm" iconOnly icon={<Icon name="search" />} aria-label={t("topbar.searchOpen")} onClick={() => { setSearchOpen(true); window.setTimeout(() => document.getElementById("q")?.focus(), 0); }} />
            <Button variant="primary" size="sm" to={project ? `/new?project=${project}` : "/new"} icon={<Icon name="plus" size="sm" />}>
              <span>{t("topbar.newTicket")}</span>
            </Button>
            <Bubbles narrow={narrow} />
            <NotificationsBell />
            <Button
              variant="ghost"
              size="sm"
              iconOnly
              icon={<Icon name={THEME_ICON[theme]} />}
              data-testid="theme-toggle"
              data-theme-value={theme}
              aria-label={t("topbar.theme", { theme: themeLabel })}
              title={themeLabel}
              onClick={cycle}
            />
          </div>
        </header>
      )}
      <div className="main" id="main" tabIndex={-1}>
        <div role="status" aria-atomic="true" className={limited ? "needs-login" : undefined}>
          {limited && (
            <Card variant="notice" state="attention">
              <Card.Body>
                <p className="notice-text">
                  <span className="notice-title"><Icon name="alert" size="sm" />{t("shell.liveLimit.title")}</span>
                  <span className="notice-hint">{t("shell.liveLimit.text")}</span>
                </p>
                <div className="notice-actions">
                  <Button size="sm" onClick={retryStream}>{t("shell.liveLimit.retry")}</Button>
                </div>
              </Card.Body>
            </Card>
          )}
        </div>
        <DatabaseFileNotice />
        <DiskLowNotice />
        <OwnerApproval />
        <PostmanNotice />
        <NudgesNotice />
        <LateNotice />
        <NeedsLoginNotice />
        <Outlet />
      </div>
      <Checklist pathname={location.pathname} />
      <HelpDialog open={helpOpen} onClose={() => setHelpOpen(false)} />
      {mobile ? <MobileBottom /> : null}
    </div>
    </AppBarProvider>
    </ShortcutHandlersProvider>
  );
}

export default AppShell;
