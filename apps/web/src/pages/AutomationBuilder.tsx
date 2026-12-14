/* /p/:slug/automations/new and /p/:slug/automations/:id/edit (CL-312 S3): the BUILDER. When / For / Then from the server's closed lists, checked by the server's own validator,
   and the preview. The name and "Ask your assistant for help" (CL-493: it opens the Chat with a line typed in) stand on top of the form. It is page only: ONLY the person's Save writes (POST, or PUT with the version read); nothing here writes unasked. A member reads.
   The state is `useBuilder` and the form is `AutomationForm` (CL-496 S2: the graph's side panel draws the same two). */
import { ArchivedBanner } from "../components/board/ArchivedProject";
import { Button, Chip } from "../components/primitives";
import { AutomationForm } from "../components/automations/builder/AutomationForm";
import { useBuilder } from "../components/automations/builder/useBuilder";
import { useParams } from "react-router-dom";
import { useAutomations } from "../api/automations";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { Notice } from "../components/Notice";
import AutomationBuilderPhone from "../mobile/pages/AutomationBuilder";
import "../components/board/board.css";
import "../components/automations/automations.css";
import "../components/automations/builder/builder.css";

export { useBuilder };

/* CL-474: under 40rem the phone view (src/mobile) builds in three steps; the state, the validation, the preview and the save are the hook's, shared by both views. */
export default function AutomationBuilderPage() {
  return usePageLayout() ? <AutomationBuilderPhone /> : <DesktopGate />;
}

/** The automation in the address is not in the project's list (any more): the list has answered and it is not in it. A new automation (no id) is never gone. */
const isGone = (id: string, list: { isSuccess: boolean; data?: { automations: { id: string }[] } }): boolean => id !== "" && list.isSuccess && !list.data?.automations.some((a) => a.id === id);

/* The desktop builder, or the one block when the automation is gone. It asks the project's list as the builder does (the same cache entry), so nothing is fetched twice. */
function DesktopGate() {
  const { slug = "", id = "" } = useParams();
  const list = useAutomations(slug);
  return isGone(id, list) ? <BuilderGone slug={slug} /> : <DesktopBuilder />;
}

/* CL-610.11: an automation that does not exist gets ONE block (what is wrong, and the way back), not the sentence above a "Loading…" line, an empty title and a Save button. */
function BuilderGone({ slug }: { slug: string }) {
  const { t } = useT();
  return (
    <main data-testid="page-automation-builder">
      <div className="page stack builder">
        <Notice title={t("automations.gone.title")} text={t("automations.builder.missing")} way={{ label: t("automations.gone.back"), to: `/p/${slug}/automations` }} testId="builder-gone" />
      </div>
    </main>
  );
}

function DesktopBuilder() {
  const b = useBuilder();
  const { t, slug, editing, project, projectState, viewOnly, readOnly, dirty, complete, canSave, save, title, missing } = b;
  return (
    <main data-testid="page-automation-builder">
      <div className="page stack builder">
        <header className="builder-head">
          <Button variant="ghost" size="sm" to={`/p/${slug}/automations`}>{t("automations.builder.back")}</Button>
          <h1>{title}</h1>
          {project ? <Chip>{project.name}</Chip> : null}
          <span className="subtle builder-head-note">{viewOnly ? t("automations.builder.readOnly") : readOnly ? "" : dirty || !editing ? t("automations.builder.notSaved") : ""}</span>
        </header>
        {projectState.archived ? <ArchivedBanner project={projectState.archived} /> : null}
        {missing ? <p role="alert">{t("automations.notFound")}</p> : null}
        <AutomationForm b={b} />
        {readOnly ? null : (
          <footer className="builder-foot">
            <Button variant="ghost" to={`/p/${slug}/automations`}>{editing && dirty ? t("automations.builder.discard") : t("automations.builder.cancel")}</Button>
            <span className="grow" />
            {!complete ? <span className="subtle">{t("automations.builder.hint.empty")}</span> : null}
            <Button variant="primary" onClick={save} disabled={!canSave} data-testid="builder-save">{editing ? t("automations.builder.saveChanges") : t("automations.builder.save")}</Button>
          </footer>
        )}
      </div>
    </main>
  );
}
