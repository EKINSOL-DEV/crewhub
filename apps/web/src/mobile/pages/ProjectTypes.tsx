/* Project types on a phone (CL-474 slice 8c): "Yours" and "Built in" as rows (`templates · skills · used by`), a tap opens the type's sheet with the actions the desktop row has (Edit
   or View, Export, Duplicate, Archive, Restore: the same mutations, the same admin checks), the app bar's + makes a type and "Import a file" opens the same dialog. Everyone reads;
   the server enforces who may write. */
import { useMemo, useState } from "react";
import type { ProjectTypeOut } from "../../api/types";
import { LoadError } from "../../components/LoadError";
import { Icon } from "../../components/Icon";
import { Button } from "../../components/primitives";
import { ExportDialog } from "../../components/settings/templates/ExportDialog";
import { ImportDialog } from "../../components/settings/templates/ImportDialog";
import { useTemplateList } from "../../api/ticketTemplates";
import { useAllTypes, useArchiveType, useRestoreType } from "../../api/projectTypes";
import { useToast } from "../../components/Toast";
import { useT } from "../../i18n";
import { TYPES, templateSummary } from "../../pages/SettingsProjectTypes";
import { useSession } from "../../state/session";
import { ownAction, useAppBar } from "../appbar";
import { CardSheet } from "../CardSheet";
import "../phone.css";
import "./settings-phone.css";

export default function ProjectTypesPhone() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const [importing, setImporting] = useState(false);
  const [exporting, setExporting] = useState<ProjectTypeOut | null>(null);
  const [open, setOpen] = useState<{ id: string; opener: HTMLElement } | null>(null);
  const list = useAllTypes(isAdmin);
  const templates = useTemplateList(false);
  const labels = Object.fromEntries((templates.data?.templates ?? []).map((x) => [x.name, x.label || x.name]));
  const all = list.data ?? [];
  const yours = all.filter((x) => x.source === "made").sort((a, b) => Number(a.archived === true) - Number(b.archived === true));
  const builtin = all.filter((x) => x.source !== "made");
  const current = open ? all.find((x) => x.id === open.id) : undefined;
  if (open && list.isSuccess && !current) setOpen(null);
  const title = t("settings.side.projectTypes");
  const action = useMemo(() => (isAdmin ? <Button variant="primary" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={t("types.new")} to={`${TYPES}/new`} /> : undefined), [t, isAdmin]);
  useAppBar({ title, action: ownAction(action) });
  const meta = (type: ProjectTypeOut) => {
    const used = type.usedBy ?? 0;
    const usedText = used === 0 ? t("types.meta.unused") : used === 1 ? t("types.meta.used.one") : t("types.meta.used.other", { n: used });
    if (type.archived) return [t("types.chip.archived"), usedText].join(" · ");
    const list = templateSummary(type.templates, labels, (k) => t(`kind.${k}`), t("types.defaultWord"));
    return [type.source === "made" ? null : t("types.chip.builtin"), list.length > 0 ? t("types.meta.templates", { list: list.join(", ") }) : t("types.meta.noTemplates"), usedText].filter(Boolean).join(" · ");
  };
  const rows = (items: readonly ProjectTypeOut[]) => (
    <ul className="phone-list">
      {items.map((ty) => (
        <li key={ty.id} data-type={ty.id} data-archived={ty.archived === true}>
          <button type="button" className="row-stack row-stack-plain" aria-haspopup="dialog" onClick={(e) => setOpen({ id: ty.id, opener: e.currentTarget })}>
            <span className="row-stack-title">{ty.label}</span>
            <span className="row-stack-meta">{meta(ty)}</span>
            <span className="trail"><Icon name="chevron-right" /></span>
          </button>
        </li>
      ))}
    </ul>
  );
  return (
    <div className="phone-page" data-testid="settings-types">
      <p className="subtle settings-intro">{t("types.intro")}</p>
      {isAdmin ? <div className="settings-toolbar"><Button size="sm" onClick={() => setImporting(true)}>{t("types.import")}</Button></div> : null}
      <LoadError query={list} what={t("types.loadError")} />
      {list.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
      {list.data && all.length === 0 ? <p className="phone-empty">{t("types.empty")}</p> : null}
      {list.data ? (
        <>
          <section aria-labelledby="types-yours">
            <div className="phone-section-head"><h2 id="types-yours">{t("types.yours")}</h2></div>
            {yours.length === 0 ? <p className="phone-empty">{t("types.empty.text")}</p> : rows(yours)}
          </section>
          <section aria-labelledby="types-builtin">
            <div className="phone-section-head"><h2 id="types-builtin">{t("types.builtin")}</h2></div>
            {rows(builtin)}
            <p className="hint settings-intro">{t("types.builtin.note")}</p>
          </section>
        </>
      ) : null}
      {open && current ? <TypeSheet type={current} opener={open.opener} labels={labels} onClose={() => setOpen(null)} onExport={() => { setOpen(null); setExporting(current); }} /> : null}
      {exporting ? <ExportDialog type={exporting} onClose={() => setExporting(null)} /> : null}
      {importing ? <ImportDialog onClose={() => setImporting(false)} /> : null}
    </div>
  );
}

function TypeSheet({ type, opener, labels, onClose, onExport }: { type: ProjectTypeOut; opener: HTMLElement; labels: Record<string, string>; onClose: () => void; onExport: () => void }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const archive = useArchiveType();
  const restore = useRestoreType();
  const made = type.source === "made";
  const templates = templateSummary(type.templates, labels, (k) => t(`kind.${k}`), t("types.defaultWord"));
  const edit = `${TYPES}/${encodeURIComponent(type.id)}`;
  return (
    <CardSheet title={type.label} onClose={onClose} opener={opener}>
      <div className="settings-sheet">
        {type.explainer ? <p className="subtle">{type.explainer}</p> : null}
        <dl className="settings-sheet-facts">
          <div><dt>{t("mobile.types.templates")}</dt><dd>{templates.length > 0 ? templates.join(", ") : t("types.meta.noTemplates")}</dd></div>
          <div><dt>{t("mobile.types.skills")}</dt><dd>{type.skills.length > 0 ? type.skills.join(", ") : t("types.meta.noSkills")}</dd></div>
        </dl>
        <div className="settings-sheet-actions">
          {type.archived ? (
            isAdmin ? <Button disabled={restore.isPending} onClick={() => restore.mutate(type.id, { onSuccess: () => { toast(t("types.restored.done", { type: type.label })); onClose(); }, onError: toastError })}>{t("types.restore")}</Button> : null
          ) : (
            <>
              <Button variant="primary" to={edit}>{made && isAdmin ? t("types.edit") : made ? t("types.view") : t("types.editTemplates")}</Button>
              {isAdmin ? <Button onClick={onExport}>{t("types.export")}</Button> : null}
              {!made && isAdmin ? <Button to={`${TYPES}/new?from=${encodeURIComponent(type.id)}`}>{t("types.duplicate")}</Button> : null}
              {made && isAdmin ? <Button disabled={archive.isPending} onClick={() => archive.mutate(type.id, { onSuccess: () => { toast(t("types.archived.done", { type: type.label })); onClose(); }, onError: toastError })}>{t("types.archive")}</Button> : null}
            </>
          )}
        </div>
      </div>
    </CardSheet>
  );
}
