/* Ticket templates on a phone (CL-474 slice 8c): one row per template (`N sections · kinds · used by`), a tap opens it, the app bar's + makes one (admin) and "Add starter
   templates" and "Show archived" stay on the page. Same list query, same starters mutation, same admin checks as the desktop page. */
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { LoadError } from "../../components/LoadError";
import { Icon } from "../../components/Icon";
import { Button, Field } from "../../components/primitives";
import { isCode, useAddStarters, useTemplateList } from "../../api/ticketTemplates";
import { useToast } from "../../components/Toast";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { ownAction, useAppBar } from "../appbar";
import "../phone.css";
import "./settings-phone.css";

export default function ProjectTemplatesPhone() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const [archived, setArchived] = useState(false);
  const list = useTemplateList(archived);
  const starters = useAddStarters();
  const [unreadable, setUnreadable] = useState(false);
  const rows = list.data?.templates ?? [];
  const title = t("settings.side.projectTemplates");
  const action = useMemo(() => (isAdmin ? <Button variant="primary" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={t("templates.new")} to="/settings/projects/section/templates/new" /> : undefined), [t, isAdmin]);
  useAppBar({ title, action: ownAction(action) });
  function addStarters() {
    setUnreadable(false);
    starters.mutate(undefined, {
      onSuccess: (res) => toast(t("templates.startersDone", { added: res.added.length, kept: res.kept.length })),
      onError: (e) => (isCode(e, "starters_unreadable") ? setUnreadable(true) : toastError(e)),
    });
  }
  return (
    <div className="phone-page" data-testid="settings-templates">
      <p className="subtle settings-intro">{isAdmin ? t("templates.intro") : t("templates.readOnly")}</p>
      <div className="settings-toolbar">
        <Field control="checkbox" label={t("templates.showArchived")} checked={archived} onChange={(e) => setArchived(e.target.checked)} />
        {isAdmin ? <Button size="sm" onClick={addStarters} disabled={starters.isPending}>{t("templates.starters")}</Button> : null}
      </div>
      {unreadable ? <p className="phone-empty" role="alert" data-testid="templates-unreadable">{t("templates.startersUnreadable")}</p> : null}
      <LoadError query={list} what={t("templates.loadError")} />
      {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
      {list.data && rows.length === 0 ? <p className="phone-empty">{t("templates.empty")}</p> : null}
      <ul className="phone-list">
        {rows.map((tpl) => {
          const used = (tpl.usedBy ?? []).length;
          const meta = [(tpl.sections.length === 1 ? t("templates.sections.one") : t("templates.sections.other", { n: tpl.sections.length })), tpl.kinds.map((k) => t(`kind.${k}`)).join(", "), tpl.archived ? t("templates.archived") : null, used === 0 ? t("templates.unused") : used === 1 ? t("templates.usedBy.one") : t("templates.usedBy.other", { n: used })].filter(Boolean).join(" · ");
          return (
            <li key={tpl.name} data-template={tpl.name} data-archived={tpl.archived === true}>
              <Link className="row-stack row-stack-plain" to={`/settings/projects/section/templates/${encodeURIComponent(tpl.name)}`}>
                <span className="row-stack-title">{tpl.label || tpl.name}</span>
                <span className="row-stack-meta">{meta}</span>
                <span className="trail"><Icon name="chevron-right" /></span>
              </Link>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
