/* /settings/projects/section/types/:id (and /new, `?from=<built-in id>` for a duplicate): the project type editor (CL-377 S2). A MADE type has a name, an explainer, the templates per
   kind of ticket and skills chosen from the reviewed ones. A BUILT-IN type is not edited: only its templates are chosen (CL-369). A member reads and cannot save. A stale save (409
   version_conflict) is told, and the person may load the other version. Text is the server's, shown as plain text. */
import { useState, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { KINDS, type ProjectTypeOut } from "../api/types";
import { Crumbs } from "../components/Crumbs";
import { editorCrumbs } from "../components/settings/settingsCrumbs";
import { Button, Card, Chip, Field, FieldError, Menu } from "../components/primitives";
import { useTemplateList, useSetTypeTemplates, isCode } from "../api/ticketTemplates";
import { idFromLabel, mappingOf, typeProblems, type TypeProblem } from "../components/settings/templates/typeEditor";
import { useAllTypes, useArchiveType, useCreateType, useRestoreType, useTypeSkills, useUpdateType } from "../api/projectTypes";
import { useToast } from "../components/Toast";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { TYPES } from "./SettingsProjectTypes";
import "../components/settings/templates/templates.css";

const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));

function Frame({ children, title }: { children: ReactNode; title: string }) {
  const { t } = useT();
  return (
    <section className="templates-page" data-testid="settings-type" aria-label={title}>
      <Crumbs items={editorCrumbs(t, { to: TYPES, title: t("types.title") }, title)} />
      {children}
    </section>
  );
}

interface EditorProps {
  start: ProjectTypeOut | null; // null = a new type from nothing
  duplicate: boolean; // a copy of a built-in one: the fields start from it, the id is new
  all: ProjectTypeOut[];
  onReload: () => void;
}

function Editor({ start, duplicate, all, onReload }: EditorProps) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const navigate = useNavigate();
  const templates = useTemplateList(false);
  const skillList = useTypeSkills();
  const create = useCreateType();
  const update = useUpdateType(start?.id ?? "");
  const assign = useSetTypeTemplates(start?.id ?? "");
  const archive = useArchiveType();
  const restore = useRestoreType();

  const creating = start === null || duplicate;
  const builtin = !creating && start.source !== "made";
  const stored = start?.templates ?? {};
  const [label, setLabel] = useState(creating ? "" : start.label);
  const [explainer, setExplainer] = useState(start?.explainer ?? "");
  const [picked, setPicked] = useState<string[]>(start?.skills ?? []);
  const [defaultChoice, setDefaultChoice] = useState<string | null>("*" in stored ? stored["*"] : start === null ? null : "");
  const [perKind, setPerKind] = useState<Record<string, string>>(Object.fromEntries(KINDS.map((k) => [k, stored[k] ?? ""])));
  const [tried, setTried] = useState(false);
  const [stale, setStale] = useState(false);
  const [serverName, setServerName] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  const others = all.filter((x) => x.id !== (creating ? "" : start.id));
  const problems = builtin || !isAdmin ? [] : typeProblems(label, explainer, defaultChoice, others, creating ? null : start.id);
  const shown = tried ? problems : [];
  const has = (p: TypeProblem) => shown.includes(p);
  const busy = create.isPending || update.isPending || assign.isPending;
  const choices = (templates.data?.templates ?? []).map((x) => ({ name: x.name, label: x.label || x.name, sections: x.sections.map((s) => s.title) }));
  const known = new Set(choices.map((c) => c.name));
  /* a template that is chosen but no longer listed (archived) stays visible, so a select never shows something the type does not have */
  const options = [...choices, ...[defaultChoice ?? "", ...Object.values(perKind)].filter((v) => v !== "" && !known.has(v)).map((v) => ({ name: v, label: v, sections: [] as string[] }))];
  const skills = skillList.data ?? [];
  const missing = start?.missingSkills ?? [];
  const nameText = (p: TypeProblem) => t(`types.editor.problem.${p}`, { name: label.trim() });

  const stateMapping = mappingOf(defaultChoice ?? "", perKind);
  const mappingChanged = JSON.stringify(stateMapping) !== JSON.stringify(mappingOf(stored["*"] ?? "", Object.fromEntries(KINDS.map((k) => [k, stored[k] ?? ""]))));

  function fail(e: unknown) {
    if (e instanceof ApiError && isCode(e, "version_conflict")) setStale(true);
    else if (e instanceof ApiError && isCode(e, "exists")) setServerName(label.trim());
    else if (e instanceof ApiError && e.status < 500 && e.status !== 401) setFailed(true);
    else toastError(e);
  }

  async function submit() {
    setTried(true);
    setServerName(null);
    setFailed(false);
    if (problems.length > 0) return;
    try {
      if (builtin) {
        await assign.mutateAsync({ templates: stateMapping });
        toast(t("types.saved", { type: start.label }));
        navigate(TYPES);
        return;
      }
      if (creating) {
        await create.mutateAsync({ id: idFromLabel(label), label: label.trim(), explainer: explainer.trim(), skills: picked, templates: stateMapping });
        toast(t("types.editor.created", { type: label.trim() }));
      } else {
        const changed = label.trim() !== start.label || explainer.trim() !== start.explainer || !sameSet(picked, start.skills);
        if (changed) await update.mutateAsync({ version: start.version ?? 0, label: label.trim(), explainer: explainer.trim(), skills: picked });
        if (mappingChanged) await assign.mutateAsync({ templates: stateMapping });
        toast(t("types.editor.saved", { type: label.trim() }));
      }
      navigate(TYPES);
    } catch (e) {
      fail(e);
    }
  }

  const bug = choices.find((c) => c.name === ((perKind.bug ?? "") !== "" ? perKind.bug : (defaultChoice ?? "")));
  const typeName = label.trim() !== "" ? label.trim() : start?.label ?? "";
  const nameError = has("nameEmpty") || has("nameNoLetters") || has("nameTaken") || has("nameBuiltin") ? nameText(shown.find((p) => p.startsWith("name")) as TypeProblem) : serverName ? nameText("nameTaken") : undefined;
  const problemCount = problems.length;
  const headTitle = creating ? t("types.editor.newTitle") : start.label;
  const used = start?.usedBy ?? 0;
  const sub = builtin ? t("types.editor.readOnly") : creating ? null : used === 0 ? t("types.editor.yours.none") : used === 1 ? t("types.editor.yours.one") : t("types.editor.yours.other", { n: used });

  return (
    <>
      <div>
        <div className="type-head">
          <h1 className="type-title">{headTitle}</h1>
          {isAdmin && !creating && !builtin ? (
            <Menu
              trigger="more"
              name={t("types.more", { name: start.label })}
              iconSize="md"
              items={[
                start.archived
                  ? { label: t("types.restore"), onSelect: () => restore.mutate(start.id, { onSuccess: () => { toast(t("types.restored.done", { type: start.label })); navigate(TYPES); }, onError: toastError }) }
                  : { label: t("types.archive"), onSelect: () => archive.mutate(start.id, { onSuccess: () => { toast(t("types.archived.done", { type: start.label })); navigate(TYPES); }, onError: toastError }) },
              ]}
            />
          ) : null}
        </div>
        {sub ? <p className="subtle">{sub}</p> : null}
      </div>

      {stale ? (
        <Card variant="notice" state="attention" role="alert" data-testid="type-stale">
          <Card.Body>
            <p className="template-notice">{t("types.editor.stale")} <Button size="sm" onClick={onReload}>{t("types.editor.reload")}</Button></p>
          </Card.Body>
        </Card>
      ) : null}
      {failed ? <p role="alert" data-testid="type-failed">{t("types.editor.errorGeneric")}</p> : null}
      {tried && problemCount > 0 ? (
        <Card variant="notice" state="attention" data-testid="type-problems">
          <Card.Body>
            <p className="notice-title">{problemCount === 1 ? t("types.editor.fixTitle.one") : t("types.editor.fixTitle.other", { n: problemCount })}</p>
            <p className="subtle">{t("types.editor.fixHint")}</p>
          </Card.Body>
        </Card>
      ) : null}

      <Card as="section" aria-labelledby="type-about">
        <Card.Header title={t("types.editor.about")} titleId="type-about" />
        <Card.Body>
          {builtin ? (
            <div className="stack template-form">
              <p className="type-explainer muted text-sm">{start.explainer}</p>
              {start.skills.length > 0 ? <div className="type-skills" aria-label={t("types.skills")}>{start.skills.map((s) => <Chip key={s}>{s}</Chip>)}</div> : null}
            </div>
          ) : (
            <div className="stack template-form">
              <Field label={t("types.editor.name")} id="type-name" value={label} maxLength={40} autoComplete="off" disabled={!isAdmin} onChange={(e) => { setLabel(e.target.value); setServerName(null); }} error={nameError} />
              <Field control="textarea" label={t("types.editor.explainer")} id="type-explainer" rows={2} maxLength={400} value={explainer} disabled={!isAdmin} onChange={(e) => setExplainer(e.target.value)} hint={t("types.editor.explainerHint")} error={has("explainerEmpty") ? t("types.editor.problem.explainer") : undefined} />
            </div>
          )}
        </Card.Body>
      </Card>

      <Card as="section" aria-labelledby="type-templates">
        <Card.Header title={t("types.editor.templates")} titleId="type-templates" action={<Link to="/settings/projects/section/templates">{t("types.editor.openTemplates")}</Link>} />
        <Card.Body>
          <div className="type-assign">
            <Field
              control="select"
              label={t("types.default")}
              id="type-default"
              value={defaultChoice ?? "?"}
              disabled={!isAdmin}
              onChange={(e) => setDefaultChoice(e.target.value)}
              error={has("defaultMissing") ? nameText("defaultMissing") : undefined}
            >
              {defaultChoice === null ? <option value="?" disabled>{t("types.editor.defaultChoose")}</option> : null}
              <option value="">{t("types.editor.noTemplate")}</option>
              {options.map((o) => <option key={o.name} value={o.name}>{o.label}</option>)}
            </Field>
            {KINDS.map((kind) => (
              <Field key={kind} control="select" label={t("types.forKind", { kind: t(`kind.${kind}`) })} id={`type-kind-${kind}`} value={perKind[kind] ?? ""} disabled={!isAdmin} onChange={(e) => setPerKind((c) => ({ ...c, [kind]: e.target.value }))}>
                <option value="">{t("types.sameAsDefault")}</option>
                {options.map((o) => <option key={o.name} value={o.name}>{o.label}</option>)}
              </Field>
            ))}
          </div>
        </Card.Body>
        {typeName !== "" && defaultChoice !== null ? (
          <Card.Footer className="subtle" data-testid="type-preview">
            {bug && bug.sections.length > 0 ? t("types.editor.preview", { kind: t("kind.bug"), type: typeName, sections: bug.sections.join(", ") }) : t("types.editor.previewEmpty", { kind: t("kind.bug"), type: typeName })}
          </Card.Footer>
        ) : null}
      </Card>

      {builtin ? null : (
        <Card as="section" aria-labelledby="type-skills">
          <Card.Header title={t("types.editor.skills")} titleId="type-skills" action={<span className="hint">{t("types.editor.skillsCount", { n: picked.filter((p) => skills.some((s) => s.name === p)).length, total: skills.length })}</span>} />
          <Card.Body>
            <fieldset className="type-skill-list">
              <legend className="sr-only">{t("types.skills")}</legend>
              {skills.map((s) => (
                <Field
                  key={s.name}
                  control="checkbox"
                  label={<b>{s.name}</b>}
                  hint={s.summary}
                  disabled={!isAdmin}
                  checked={picked.includes(s.name)}
                  onChange={(e) => setPicked((cur) => (e.target.checked ? [...cur, s.name] : cur.filter((x) => x !== s.name)))}
                />
              ))}
            </fieldset>
            {picked.length === 0 ? <p className="hint">{t("types.editor.skillsNone")}</p> : null}
            {missing.length > 0 ? <p className="hint" role="status" data-testid="type-missing-skills">{t("types.editor.skillsMissing", { list: missing.join(", ") })}</p> : null}
          </Card.Body>
          <Card.Footer className="subtle">{t("types.editor.skillsNote")}</Card.Footer>
        </Card>
      )}

      {isAdmin ? (
        <div className="cluster template-actions type-actions">
          {tried && problemCount > 0 ? <FieldError>{problemCount === 1 ? t("types.editor.fix.one") : t("types.editor.fix.other", { n: problemCount })}</FieldError> : null}
          <Button variant="ghost" to={TYPES}>{t("types.editor.cancel")}</Button>
          <Button variant="primary" onClick={() => void submit()} disabled={busy || (tried && problemCount > 0)} data-testid="type-save">{builtin ? t("types.save") : t("types.editor.save")}</Button>
        </div>
      ) : null}
    </>
  );
}

export default function SettingsProjectTypePage() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  const list = useAllTypes(isAdmin);
  const all = list.data ?? [];
  const isNew = id === "new";
  const from = isNew ? params.get("from") : null;
  const source = isNew ? (from ? all.find((x) => x.id === from) ?? null : null) : all.find((x) => x.id === id) ?? null;
  const [gen, setGen] = useState(0);
  const title = isNew ? t("types.editor.newTitle") : source?.label ?? t("types.title");

  if (list.isPending) return <Frame title={title}><p role="status">{t("common.loading")}</p></Frame>;
  if (list.isError) return <Frame title={title}><p role="alert">{t("types.loadError")}</p></Frame>;
  if ((!isNew && source === null) || (isNew && from && source === null)) return <Frame title={title}><p role="alert" data-testid="type-missing">{t("types.editor.notFound")}</p></Frame>;
  /* keyed by what the server holds, so a reload (or a change by somebody else) resets the form to it */
  return (
    <Frame title={title}>
      <Editor key={`${id}:${from ?? ""}:${gen}:${source?.version ?? 0}:${JSON.stringify(source?.templates ?? {})}`} start={source} duplicate={isNew && source !== null} all={all} onReload={() => { setGen((g) => g + 1); void list.refetch(); }} />
    </Frame>
  );
}
