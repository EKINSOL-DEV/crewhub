/* /settings shell: the section tab bar (menu-tabs) directly under the top bar, edge to edge, and an <Outlet/> for the section (CL-197). CL-610.11: the page's title "Settings" is
   a visually hidden h1 (the kit's `.sr-only`): the tab bar names the section and every page has its own card titles, so a fixed title and one sentence no longer take the top of each page. */
import { Outlet } from "react-router-dom";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { usePageLayout } from "../../mobile/layout";
import { SettingsLayoutPhone } from "../../mobile/pages/Settings";
import { SectionTabs } from "../nav/SectionTabs";
import { SETTINGS_SECTIONS } from "./sections";
import "./settings.css";

/* CL-474: on a phone (picked when the page opens, mobile/layout.ts) the layout is src/mobile/pages/Settings.tsx; the desktop layout below is unchanged. */
export default function SettingsLayout() {
  return usePageLayout() ? <SettingsLayoutPhone /> : <DesktopSettingsLayout />;
}

function DesktopSettingsLayout() {
  const { t } = useT();
  const { isAdmin, isDesktop } = useSession();
  const tabs = SETTINGS_SECTIONS.filter((s) => (isAdmin || !s.adminOnly) && (isDesktop || !s.desktopOnly)).map((s) => ({ key: s.key, label: t(s.label), to: s.path, icon: s.icon }));
  return (
    <>
      <SectionTabs tabs={tabs} label={t("settings.menu")} testId="settings-menu" wrap />
      <main className="page" data-testid="page-settings">
        <h1 className="sr-only">{t("settings.title")}</h1>
        <div className="settings-content">
          <Outlet />
        </div>
      </main>
    </>
  );
}
