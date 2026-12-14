/* /settings/projects/section/templates: the ticket templates (CL-369 part 2). Everyone signed in reads the list; owners and admins also get "New template" and
   "Add starter templates" (the server enforces it). */
import { useState } from "react";
import { Link } from "react-router-dom";
import { Button, Card, Chip, Field } from "../components/primitives";
import { useToast } from "../components/Toast";
import { isCode, useAddStarters, useTemplateList } from "../api/ticketTemplates";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import ProjectTemplatesPhone from "../mobile/pages/ProjectTemplates";
import { useSession } from "../state/session";
import "../components/settings/templates/templates.css";

/* CL-474: the phone view is src/mobile/pages/ProjectTemplates.tsx; the desktop page below is unchanged. */
export default function SettingsProjectTemplatesPage() {
  return usePageLayout() ? <ProjectTemplatesPhone /> : <DesktopSettingsProjectTemplatesPage />;
}

function DesktopSettingsProjectTemplatesPage() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const [archived, setArchived] = useState(false);
  const list = useTemplateList(archived);
  const starters = useAddStarters();
  const [unreadable, setUnreadable] = useState(false);
  const rows = list.data?.templates ?? [];

  function addStarters() {
    setUnreadable(false);
    starters.mutate(undefined, {
      onSuccess: (res) => toast(t("templates.startersDone", { added: res.added.length, kept: res.kept.length })),
      onError: (e) => (isCode(e, "starters_unreadable") ? setUnreadable(true) : toastError(e)),
    });
  }

  return (
    <section className="templates-page" data-testid="settings-templates" aria-label={t("templates.title")}>
      <div className="templates-toolbar">
        <p className="subtle">{isAdmin ? t("templates.intro") : t("templates.readOnly")}</p>
        <div className="templates-toolbar-actions">
          <Field control="checkbox" label={t("templates.showArchived")} checked={archived} onChange={(e) => setArchived(e.target.checked)} />
          {isAdmin ? (
            <>
              <Button onClick={addStarters} disabled={starters.isPending} data-testid="templates-starters">{t("templates.starters")}</Button>
              <Button variant="primary" to="/settings/projects/section/templates/new" data-testid="templates-new">{t("templates.new")}</Button>
            </>
          ) : null}
        </div>
      </div>
      {unreadable ? <p role="alert" data-testid="templates-unreadable">{t("templates.startersUnreadable")}</p> : null}
      <LoadError query={list} what={t("templates.loadError")} />
      {list.isPending ? <p role="status">{t("common.loading")}</p> : null}
      {list.data && rows.length === 0 ? <p className="subtle">{t("templates.empty")}</p> : null}
      {rows.map((tpl) => (
        <Card key={tpl.name} as="section" aria-label={tpl.label}>
          <Card.Body>
            <div className="template-row" data-template={tpl.name} data-archived={tpl.archived === true}>
              <div className="template-row-main">
                <Link className="template-row-name" to={`/settings/projects/section/templates/${encodeURIComponent(tpl.name)}`}>{tpl.label || tpl.name}</Link>
                <span className="template-row-facts">
                  <span>{tpl.sections.length === 1 ? t("templates.sections.one") : t("templates.sections.other", { n: tpl.sections.length })}</span>
                  {tpl.kinds.map((k) => <Chip key={k}>{t(`kind.${k}`)}</Chip>)}
                  {tpl.archived ? <Chip>{t("templates.archived")}</Chip> : null}
                  <Chip>{(tpl.usedBy ?? []).length === 0 ? t("templates.unused") : (tpl.usedBy ?? []).length === 1 ? t("templates.usedBy.one") : t("templates.usedBy.other", { n: (tpl.usedBy ?? []).length })}</Chip>
                </span>
              </div>
              <Button size="sm" to={`/settings/projects/section/templates/${encodeURIComponent(tpl.name)}`}>{isAdmin ? t("templates.edit") : t("templates.view")}</Button>
            </div>
          </Card.Body>
        </Card>
      ))}
    </section>
  );
}
