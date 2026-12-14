/* /settings/projects/section/types: the project types (CL-294, CL-377 S2). "Yours" = the types a person made (an admin also sees the archived ones); "Built in" = the reviewed file that
   comes with crewhub (never edited: duplicate one, or choose its templates). Everyone reads; owners and admins make, duplicate, archive and restore (the server enforces it). All text
   (names, explainers, skills) is the server's and shown as plain text. The editor is `SettingsProjectType`. */
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Button, Card, Chip, Menu } from "../components/primitives";
import type { ProjectTypeOut } from "../api/types";
import { useToast } from "../components/Toast";
import { ExportDialog } from "../components/settings/templates/ExportDialog";
import { ImportDialog } from "../components/settings/templates/ImportDialog";
import { useAllTypes, useArchiveType, useRestoreType } from "../api/projectTypes";
import { useTemplateList } from "../api/ticketTemplates";
import { LoadError } from "../components/LoadError";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import ProjectTypesPhone from "../mobile/pages/ProjectTypes";
import { useSession } from "../state/session";
import "../components/settings/templates/templates.css";

export const TYPES = "/settings/projects/section/types";

/** "Social post (default, task), Bug (bug)": each assigned template once, with the kinds it is chosen for. */
export function templateSummary(templates: Record<string, string> | undefined, labels: Record<string, string>, kindName: (k: string) => string, defaultName: string): string[] {
  const by = new Map<string, string[]>();
  for (const [key, name] of Object.entries(templates ?? {})) {
    if (name === "") continue;
    by.set(name, [...(by.get(name) ?? []), key === "*" ? defaultName : kindName(key)]);
  }
  return [...by].map(([name, keys]) => `${labels[name] ?? name} (${keys.join(", ")})`);
}

function Row({ type, labels }: { type: ProjectTypeOut; labels: Record<string, string> }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const archive = useArchiveType();
  const restore = useRestoreType();
  const [exporting, setExporting] = useState(false);
  const made = type.source === "made";
  const used = type.usedBy ?? 0;
  const templates = templateSummary(type.templates, labels, (k) => t(`kind.${k}`), t("types.defaultWord"));
  const usedText = used === 0 ? t("types.meta.unused") : used === 1 ? t("types.meta.used.one") : t("types.meta.used.other", { n: used });
  const archivedText = used === 0 ? t("types.meta.archived.none") : used === 1 ? t("types.meta.archived.one") : t("types.meta.archived.other", { n: used });
  const meta = type.archived
    ? archivedText
    : [
        templates.length > 0 ? t("types.meta.templates", { list: templates.join(", ") }) : t("types.meta.noTemplates"),
        type.skills.length > 0 ? t("types.meta.skills", { list: type.skills.join(", ") }) : t("types.meta.noSkills"),
        usedText,
      ].join(" · ");
  const edit = `${TYPES}/${encodeURIComponent(type.id)}`;

  return (
    <div className="type-row" data-testid="type-row" data-type={type.id} data-archived={type.archived === true}>
      <div className="template-row-main">
        <span className="template-row-name">
          {type.label} {type.archived ? <Chip>{t("types.chip.archived")}</Chip> : null}
          {!made ? <Chip>{t("types.chip.builtin")}</Chip> : null}
        </span>
        <span className="template-row-facts">{meta}</span>
      </div>
      <div className="cluster template-actions">
        {type.archived ? (
          isAdmin ? (
            <Button size="sm" disabled={restore.isPending} onClick={() => restore.mutate(type.id, { onSuccess: () => toast(t("types.restored.done", { type: type.label })), onError: toastError })}>{t("types.restore")}</Button>
          ) : null
        ) : (
          <>
            <Button size="sm" to={edit}>{made && isAdmin ? t("types.edit") : made ? t("types.view") : t("types.editTemplates")}</Button>
            {isAdmin ? <Button size="sm" onClick={() => setExporting(true)} data-testid="type-export">{t("types.export")}</Button> : null}
            {!made && isAdmin ? <Button size="sm" to={`${TYPES}/new?from=${encodeURIComponent(type.id)}`}>{t("types.duplicate")}</Button> : null}
            {made && isAdmin ? (
              <Menu
                trigger="more"
                name={t("types.more", { name: type.label })}
                iconSize="md"
                items={[{ label: t("types.archive"), onSelect: () => archive.mutate(type.id, { onSuccess: () => toast(t("types.archived.done", { type: type.label })), onError: toastError }) }]}
              />
            ) : null}
          </>
        )}
      </div>
      {exporting ? <ExportDialog type={type} onClose={() => setExporting(false)} /> : null}
    </div>
  );
}

/* CL-474: the phone view is src/mobile/pages/ProjectTypes.tsx; the desktop page below is unchanged. */
export default function SettingsProjectTypesPage() {
  return usePageLayout() ? <ProjectTypesPhone /> : <DesktopSettingsProjectTypesPage />;
}

function DesktopSettingsProjectTypesPage() {
  const { t } = useT();
  const navigate = useNavigate();
  const { isAdmin } = useSession();
  const [importing, setImporting] = useState(false);
  const list = useAllTypes(isAdmin);
  const templates = useTemplateList(false);
  const labels = Object.fromEntries((templates.data?.templates ?? []).map((x) => [x.name, x.label || x.name]));
  const all = list.data ?? [];
  const yours = all.filter((x) => x.source === "made").sort((a, b) => Number(a.archived === true) - Number(b.archived === true));
  const builtin = all.filter((x) => x.source !== "made");

  return (
    <section className="templates-page" data-testid="settings-types" aria-label={t("types.title")}>
      <div className="templates-toolbar">
        <p className="subtle">{t("types.intro")}</p>
        {isAdmin ? (
          <div className="cluster template-actions">
            <Button variant="primary" to={`${TYPES}/new`} data-testid="types-new">{t("types.new")}</Button>
            <Button onClick={() => setImporting(true)} data-testid="types-import">{t("types.import")}</Button>
          </div>
        ) : null}
      </div>
      {importing ? <ImportDialog onClose={() => setImporting(false)} /> : null}
      <LoadError query={list} what={t("types.loadError")} />
      {list.isPending ? <p role="status">{t("common.loading")}</p> : null}
      {list.data && all.length === 0 ? <p className="subtle">{t("types.empty")}</p> : null}
      {list.data ? (
        <>
          <Card as="section" aria-labelledby="types-yours" data-testid="types-yours">
            <Card.Header title={t("types.yours")} titleId="types-yours" action={<span className="hint">{t("types.yours.hint")}</span>} />
            {yours.length === 0 ? (
              <Card.Body>
                <div className="types-empty">
                  <h3 className="types-empty-title">{t("types.empty.title")}</h3>
                  <p className="subtle">{t("types.empty.text")}</p>
                  {isAdmin ? (
                    <div className="cluster template-actions">
                      <Button variant="primary" to={`${TYPES}/new`}>{t("types.new")}</Button>
                      <Menu
                        name={t("types.duplicateMenu")}
                        trigger={{ label: t("types.duplicateMenu") }}
                        items={builtin.map((b) => ({ label: b.label, onSelect: () => navigate(`${TYPES}/new?from=${encodeURIComponent(b.id)}`) }))}
                      />
                    </div>
                  ) : null}
                </div>
              </Card.Body>
            ) : (
              <Card.Body>{yours.map((ty) => <Row key={ty.id} type={ty} labels={labels} />)}</Card.Body>
            )}
          </Card>
          <Card as="section" aria-labelledby="types-builtin" data-testid="types-builtin">
            <Card.Header title={t("types.builtin")} titleId="types-builtin" action={<span className="hint">{t("types.builtin.hint")}</span>} />
            <Card.Body>{builtin.map((ty) => <Row key={`${ty.id}:${JSON.stringify(ty.templates ?? {})}`} type={ty} labels={labels} />)}</Card.Body>
          </Card>
          <p className="hint">{t("types.builtin.note")}</p>
        </>
      ) : null}
    </section>
  );
}
