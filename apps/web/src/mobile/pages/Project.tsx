/* One project's settings on a phone (CL-474 slice 8c): the app bar names the project (Back goes to the list), the eight pages (General, Lead and session, Repos,
   Features, Rules, Labels, History, Danger zone) are one scrolling row of segmented buttons instead of the side menu, and the page shows under it. The pages, the project query,
   the read-only state of an archived project and the admin check are the desktop's; this is only the frame. */
import { Outlet } from "react-router-dom";
import type { ProjectOut } from "../../api/types";
import { Card } from "../../components/primitives";
import type { SideGroupDef } from "../../components/settings/sideMenus";
import { useT } from "../../i18n";
import { useMemo } from "react";
import { NO_ACTION, useAppBar } from "../appbar";
import { PhoneTabs } from "../PhoneTabs";
import "../phone.css";
import "./settings-phone.css";

export function ProjectFrame({ slug, project, ctx, defs }: { slug: string; project: ProjectOut | undefined; ctx: unknown; defs: readonly SideGroupDef[] }) {
  const { t } = useT();
  const items = useMemo(() => defs.flatMap((g) => g.items.map((i) => ({ ...i, label: t(i.label) }))), [defs, t]);
  useAppBar({ title: project?.name ?? slug, action: NO_ACTION }); // CL-610.10: a settings page, no New ticket button
  return (
    <>
      <PhoneTabs label={t("settings.side.projectPages")} items={items} testId="settings-side-project" />
      {project?.archivedAt ? (
        <Card variant="notice" data-testid="project-archived" role="status">
          <Card.Body>
            <p>{t("project.archivedNotice")}</p>
          </Card.Body>
        </Card>
      ) : null}
      <Outlet context={ctx} />
    </>
  );
}
