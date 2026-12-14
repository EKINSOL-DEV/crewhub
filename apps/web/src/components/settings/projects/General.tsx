/* Project page, General card: name, description, colour, icon, the key (editable only while the project has had no ticket) and
   the project's folders (CL-43: the root folder its agents launch in, plus extra folders, one per line).
   Saved with the `revision` the page loaded; a 409 reloads the project and says so. The slug is shown, never edited. */
import { useState, type FormEvent } from "react";
import type { PatchProjectRequest, ProjectColor, ProjectIcon, ProjectOut } from "../../../api/types";
import { useT } from "../../../i18n";
import { Icon, type IconName } from "../../Icon";
import { Button, Card, Chip, Field } from "../../primitives";
import { useToast } from "../../Toast";
import { PictureControl } from "../PictureControl";
import { ProjectMark } from "../../ProjectMark";
import { ChoiceMenu } from "./ChoiceMenu";
import { useAgents } from "../../../api/agents";
import { extraProblem, FOLDER_MAX, outsideHome, parseFolders, rootProblem, usualPlace } from "./folders";
import { FolderChecks } from "./FolderChecks";
import { StartStatus } from "./StartStatus";
import { isConflict } from "../../../api/errors";
import { useProjectTypes } from "../../../api/projectTypes";
import { useKeyCheck, usePatchProject } from "../../../api/projects";
import { Link } from "react-router-dom";
import { useTemplateList } from "../../../api/ticketTemplates";
import { useSession } from "../../../state/session";

export const COLORS: readonly ProjectColor[] = ["coral", "tangerine", "circle", "mist", "ink"];
export const ICONS: readonly ProjectIcon[] = ["home", "inbox", "bot", "spark", "users", "star", "folder"];

/* Remounted when one of ITS OWN fields changes on the server (the `key` at the call site), so it starts again from what the
   server holds; a save of another card moves the revision but leaves this form and its edits alone. */
function GeneralForm({ project, readOnly }: { project: ProjectOut; readOnly: boolean }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const patch = usePatchProject(project.slug);
  const [name, setName] = useState(project.name);
  const [description, setDescription] = useState(project.description);
  const [key, setKey] = useState(project.key);
  const [color, setColor] = useState<ProjectColor | null>(project.color);
  const [icon, setIcon] = useState<ProjectIcon | null>(project.icon);
  const [root, setRoot] = useState(project.rootFolder ?? "");
  /* CL-294: the project's type ("" = none). Locked for an archived project and for anybody who is not an admin (this page is admin-only; the lock is the defence). */
  const [type, setType] = useState(project.type ?? "");
  const types = useProjectTypes();
  const templateNames = useTemplateList(false).data?.templates;
  const { isAdmin } = useSession();
  const typeLocked = readOnly || !isAdmin;
  const [extraText, setExtraText] = useState(project.extraFolders.join("\n"));
  const rootPath = root.trim();
  const extra = parseFolders(extraText);
  const rootBad = rootProblem(rootPath);
  /* CL-283: the home the server validates folders with, for an admin only (an older server or a member: null, and this field is as it was). */
  const home = useAgents().data?.agentHome ?? null;
  const place = home ? usualPlace(home, project.slug) : null;
  const extraBad = extraProblem(extra, rootPath);
  const keyChanged = !project.keyLocked && key !== project.key;
  const check = useKeyCheck(key, !keyChanged);
  const keyProblem = keyChanged ? (check.result ? (!check.result.valid ? "invalid" : check.result.reserved ? "reserved" : check.result.taken ? "taken" : null) : null) : null;

  const body: Omit<PatchProjectRequest, "revision"> = {
    ...(name.trim() !== project.name ? { name: name.trim() } : {}),
    ...(description.trim() !== project.description ? { description: description.trim() } : {}),
    ...(keyChanged ? { key } : {}),
    ...(color !== project.color ? { color } : {}),
    ...(icon !== project.icon ? { icon } : {}),
    ...(rootPath !== (project.rootFolder ?? "") ? { rootFolder: rootPath === "" ? null : rootPath } : {}),
    ...(type !== (project.type ?? "") ? { type: type === "" ? null : type } : {}),
    ...(JSON.stringify(extra) !== JSON.stringify(project.extraFolders) ? { extraFolders: extra } : {}),
  };
  const dirty = Object.keys(body).length > 0;
  const blocked =
    readOnly || !dirty || name.trim() === "" || keyProblem !== null || (keyChanged && check.pending) || rootBad !== null || extraBad !== null || patch.isPending;

  function submit(e: FormEvent) {
    e.preventDefault();
    if (blocked) return;
    patch.mutate({ revision: project.revision, ...body }, {
      onSuccess: () => toast(t("project.saved", { name: name.trim() })),
      onError: (err) => (isConflict(err) ? toast(t("project.conflictTitle"), t("project.conflictText")) : toastError(err)),
    });
  }

  const keyHint = !keyChanged
    ? undefined
    : check.pending
      ? t("projects.key.checking")
      : keyProblem
        ? undefined
        : check.result
          ? t("projects.key.ok", { key })
          : undefined;
  return (
    <Card.Body as="form" className="stack project-form" onSubmit={submit} aria-label={t("project.general")}>
      <div className="form-row">
        <Field label={t("project.general.name")} id="project-name" required maxLength={80} value={name} disabled={readOnly} onChange={(e) => setName(e.target.value)} />
        <Field label={t("project.general.slug")} id="project-slug" value={project.slug} readOnly hint={t("project.general.slugHint")} />
      </div>
      <div className="form-row">
        {project.keyLocked ? (
          <div className="cluster project-facts" data-testid="key-locked">
            <Chip>{t("project.general.keyLocked", { key: project.key, n: project.ticketTotal })}</Chip>
            <span className="project-route">{t("project.general.keyLockedHint")}</span>
          </div>
        ) : (
          <Field
            label={t("project.general.key")}
            id="project-key"
            value={key}
            maxLength={8}
            disabled={readOnly}
            onChange={(e) => setKey(e.target.value.toUpperCase())}
            error={keyProblem ? t(`projects.key.${keyProblem}`, { key }) : undefined}
            hint={keyHint ?? t("projects.key.hint")}
          />
        )}
      </div>
      <Field
        control="textarea"
        label={t("project.general.description")}
        id="project-description"
        rows={3}
        maxLength={500}
        value={description}
        disabled={readOnly}
        hint={t("project.general.descriptionHint", { n: description.length })}
        onChange={(e) => setDescription(e.target.value)}
      />
      {types.length > 0 ? (
        <Field control="select" label={t("project.type.label")} id="project-type" value={type} disabled={typeLocked} onChange={(e) => setType(e.target.value)} hint={types.find((x) => x.id === type)?.explainer}>
          <option value="">{t("project.type.none")}</option>
          {types.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
          {type !== "" && !types.some((x) => x.id === type) ? <option value={type}>{type}</option> : null /* a type the list no longer has: shown as it is, never silently changed */}
        </Field>
      ) : null}
      {(() => {
        /* CL-369 part 2: which template this project's type offers per kind, read only; the Types page changes it. */
        const assigned = types.find((x) => x.id === project.type)?.templates ?? {};
        const nameOf = (n: string) => templateNames?.find((x) => x.name === n)?.label ?? n;
        const parts = Object.entries(assigned).map(([k, n]) => (k === "*" ? t("project.templates.default", { name: nameOf(n) }) : t("project.templates.kind", { kind: t(`kind.${k}`), name: nameOf(n) })));
        return project.type && parts.length > 0 ? (
          <p className="subtle" data-testid="project-templates-line">
            {t("project.templates.line", { list: parts.join(" · ") })} <Link to="/settings/projects/section/types">{t("project.templates.link")}</Link>
          </p>
        ) : null;
      })()}
      <Field
        label={t("project.general.rootFolder")}
        id="project-root-folder"
        value={root}
        maxLength={FOLDER_MAX}
        disabled={readOnly}
        spellCheck={false}
        autoComplete="off"
        placeholder={place ?? t("project.general.rootFolderPlaceholder")}
        onChange={(e) => setRoot(e.target.value)}
        error={rootBad ? (home && rootBad === "bad" ? t("project.general.folder.badHome", { home, path: place ?? "" }) : t(`project.general.folder.${rootBad}`)) : undefined}
        hint={home && outsideHome(rootPath, home) ? t("project.general.rootFolderOutside", { home }) : home ? t("project.general.rootFolderHintHome", { home, path: place ?? "" }) : t("project.general.rootFolderHint")}
      />
      {place && !readOnly && rootPath !== place ? (
        <div><Button variant="ghost" size="sm" data-testid="root-use" onClick={() => setRoot(place)}>{t("project.general.rootFolderUse", { path: place })}</Button></div>
      ) : null}
      <Field
        control="textarea"
        label={t("project.general.extraFolders")}
        id="project-extra-folders"
        rows={3}
        value={extraText}
        disabled={readOnly}
        spellCheck={false}
        onChange={(e) => setExtraText(e.target.value)}
        error={extraBad ? t(`project.general.folder.${extraBad}`) : undefined}
        hint={t("project.general.extraFoldersHint")}
      />
      <FolderChecks slug={project.slug} id="project-folder-checks" />
      <StartStatus slug={project.slug} archived={readOnly} />
      <PictureControl kind="project" name={project.slug} label={t("project.picture")} imageUrl={project.imageUrl} disabled={readOnly} mark={<ProjectMark project={project} />} />
      <div className="project-choices">
        <ChoiceMenu label={t("projects.color")} value={color} disabled={readOnly} onChange={(v) => setColor(v as ProjectColor | null)} choices={COLORS.map((c) => ({ value: c, label: t(`projects.color.${c}`) }))} />
        <ChoiceMenu
          label={t("projects.icon")}
          value={icon}
          disabled={readOnly}
          onChange={(v) => setIcon(v as ProjectIcon | null)}
          choices={ICONS.map((i) => ({ value: i, label: t(`projects.icon.${i}`), icon: <Icon name={i as IconName} size="sm" /> }))}
        />
      </div>
      <div>
        <Button variant="primary" type="submit" disabled={blocked}>{t("project.general.save")}</Button>
      </div>
    </Card.Body>
  );
}

export function General({ project, readOnly }: { project: ProjectOut; readOnly: boolean }) {
  const { t } = useT();
  return (
    <Card as="section" aria-labelledby="general-title" data-testid="project-general">
      <Card.Header title={t("project.general")} titleId="general-title" />
      <GeneralForm
        key={JSON.stringify([project.name, project.description, project.key, project.color, project.icon, project.imageUrl, project.rootFolder, project.type, project.extraFolders])}
        project={project}
        readOnly={readOnly}
      />
    </Card>
  );
}
