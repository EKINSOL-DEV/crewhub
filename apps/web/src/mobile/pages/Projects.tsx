/* Project Settings on a phone (CL-474 slice 8c): the table becomes rows (`KEY · lead · tickets · state`), a tap opens the project, the app bar's + opens the New project wizard
   and "Show archived" stays a checkbox. Reordering (Move up, Move down) moves to a sheet behind "Order": the same mutation, with the same compare-and-swap on the order's
   revision. Admin only, as on the desktop. */
import { useCallback, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { ProjectOut } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { Icon } from "../../components/Icon";
import { ProjectMark } from "../../components/ProjectMark";
import { Button, Field } from "../../components/primitives";
import AdminOnly from "../../components/settings/AdminOnly";
import { isConflict } from "../../api/errors";
import { useAdminProjects, useReorderProjects } from "../../api/projects";
import { useToast } from "../../components/Toast";
import { useT } from "../../i18n";
import { useAppBar } from "../appbar";
import { CardSheet } from "../CardSheet";
import { nameOrOff } from "../../components/leadName";
import "../phone.css";
import "./settings-phone.css";

export default function ProjectsPhone() {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const [archived, setArchived] = useState(false);
  const [ordering, setOrdering] = useState<HTMLElement | null>(null);
  const list = useAdminProjects(archived);
  const reorder = useReorderProjects();
  const rows = list.data?.projects ?? [];
  const active = rows.filter((p) => p.archivedAt === null);
  const title = t("projects.title");
  const action = useMemo(() => <Button variant="primary" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={t("projects.new")} to="/settings/projects/new" />, [t]);
  useAppBar({ title, action });
  const order = useCallback((e: { currentTarget: HTMLElement }) => setOrdering(e.currentTarget), []);

  function move(slug: string, by: -1 | 1) {
    const slugs = active.map((p) => p.slug);
    const at = slugs.indexOf(slug);
    const to = at + by;
    if (at < 0 || to < 0 || to >= slugs.length) return;
    [slugs[at], slugs[to]] = [slugs[to], slugs[at]];
    reorder.mutate({ orderRevision: list.data?.orderRevision ?? 1, slugs }, {
      onSuccess: () => toast(t("projects.moved")),
      onError: (e) => (isConflict(e) ? toast(t("project.conflictTitle"), t("project.conflictText")) : toastError(e)),
    });
  }
  const meta = (p: ProjectOut) => [p.key, nameOrOff(t, p.lead.displayName, p.leadOff), t("mobile.projects.tickets", { n: p.ticketTotal }), p.archivedAt !== null ? t("projects.archived") : null].filter(Boolean).join(" · ");
  return (
    <AdminOnly>
      <div className="phone-page" data-testid="settings-projects">
        <div className="settings-toolbar">
          <Field control="checkbox" label={t("projects.showArchived")} checked={archived} onChange={(e) => setArchived(e.target.checked)} />
          {active.length > 1 ? <Button size="sm" aria-haspopup="dialog" onClick={order}>{t("mobile.projects.order")}</Button> : null}
        </div>
        <LoadError query={list} what={t("projects.loadError")} />
        {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        {list.isSuccess && rows.length === 0 ? <p className="phone-empty">{t("projects.empty")}</p> : null}
        <ul className="phone-list">
          {rows.map((p) => (
            <li key={p.id} data-slug={p.slug}>
              <Link className="row-stack" to={`/settings/projects/${p.slug}`}>
                <span className="lead"><ProjectMark project={p} /></span>
                <span className="row-stack-title">{p.name}</span>
                <span className="row-stack-meta">{meta(p)}</span>
                <span className="trail"><Icon name="chevron-right" /></span>
              </Link>
            </li>
          ))}
        </ul>
      </div>
      {ordering ? (
        <CardSheet title={t("mobile.projects.order")} onClose={() => setOrdering(null)} opener={ordering}>
          <ul className="settings-sheet settings-order">
            {active.map((p, i) => (
              <li key={p.id} className="settings-order-row">
                <span className="settings-order-name">{p.name}</span>
                <Button size="sm" iconOnly icon={<Icon name="arrow-up" size="sm" />} aria-label={t("projects.moveUp", { name: p.name })} disabled={i === 0 || reorder.isPending || list.isFetching} onClick={() => move(p.slug, -1)} />
                <Button size="sm" iconOnly icon={<Icon name="arrow-down" size="sm" />} aria-label={t("projects.moveDown", { name: p.name })} disabled={i === active.length - 1 || reorder.isPending || list.isFetching} onClick={() => move(p.slug, 1)} />
              </li>
            ))}
          </ul>
        </CardSheet>
      ) : null}
    </AdminOnly>
  );
}
