/* The route element of a Settings section with a side menu: translates the section's groups and lays the item's page beside them. */
import { useMemo } from "react";
import { Outlet } from "react-router-dom";
import { usePageLayout } from "../../mobile/layout";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { PhoneTabs } from "../../mobile/PhoneTabs";
import { SideLayout } from "../nav/SideMenu";
import { translateGroups, type SideGroupDef } from "./sideMenus";

/* `phoneFlat`, `phoneTabs` (CL-474): on a phone the section's items are rows of the settings index, so the side menu is not drawn and only the item's page shows. */
export default function SettingsSide({ defs, label, testId, context, phoneFlat, phoneTabs }: { defs: readonly SideGroupDef[]; label: string; testId: string; context?: unknown; phoneFlat?: boolean; phoneTabs?: boolean }) {
  const phone = usePageLayout();
  const { t } = useT();
  const { isOwner, isAdmin, isDesktop } = useSession();
  /* An owner-only item (Terminals) is not in the menu of anyone else; an admin-only one (Project Settings) not in a member's. */
  /* Inside the desktop app (CL-453) a browser-only item is left out and an item with an app label takes it. */
  const shown = useMemo(() => defs.map((g) => ({ ...g, items: g.items.filter((i) => (!i.ownerOnly || isOwner) && (!i.adminOnly || isAdmin) && !(isDesktop && i.browserOnly)).map(({ appLabel, browserOnly: _b, ...i }) => (isDesktop && appLabel ? { ...i, label: appLabel } : i)) })).filter((g) => g.items.length > 0), [defs, isOwner, isAdmin, isDesktop]);
  const groups = useMemo(() => translateGroups(t, shown), [t, shown]);
  if (phone && phoneFlat) return <Outlet context={context} />;
  /* `phoneTabs`: a section whose pages are siblings (Projects, Types, Templates) shows them as a segmented row above the page */
  if (phone && phoneTabs) return <><PhoneTabs label={t(label)} items={groups.flatMap((g) => g.items)} testId={testId} /><Outlet context={context} /></>;
  return <SideLayout groups={groups} label={t(label)} testId={testId} context={context} />;
}
