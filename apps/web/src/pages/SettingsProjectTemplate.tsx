/* /settings/projects/section/templates/:name (and /new): the template editor (CL-369 part 2). The body is the ticket editor itself (profile `ticket`, no attachments): a
   section is a level 2 heading. The Hints card has one Field per LIVE heading; a hint is placeholder text in the editor and is never stored in a ticket. A member reads
   the sections and cannot save. A stale save (409 version_conflict) is told, and the person may load the other version; archiving an assigned template (409
   template_assigned) names the types. */
import { useMemo, useState, type ReactNode } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { ApiError } from "../api/client";
import type { TemplateFull, TicketTemplate } from "../api/types";
import { Crumbs } from "../components/Crumbs";
import { LoadError } from "../components/LoadError";
import { Notice } from "../components/Notice";
import { editorCrumbs } from "../components/settings/settingsCrumbs";
import RichTextEditor, { EMPTY_RICH_DOC, type RichDoc } from "../components/richtext/RichTextEditor";
import { Button, Card, Field } from "../components/primitives";
import { useProjectTypes } from "../api/projectTypes";
import { assignedTypes, isCode, useArchiveTemplate, useCreateTemplate, useRestoreTemplate, useSaveTemplate, useTemplate } from "../api/ticketTemplates";
import { useToast } from "../components/Toast";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import "../components/settings/templates/templates.css";

const KINDS: TicketTemplate["kinds"] = ["task", "feature", "bug", "question", "grill"];
const NAME = /^[a-z][a-z0-9-]{0,39}$/;
const LIST = "/settings/projects/section/templates";

/** The level 2 headings of a document, in order (their plain text), the live sections. */
export function headingsOf(doc: Record<string, unknown> | undefined): string[] {
  const out: string[] = [];
  const text = (n: unknown): string => {
    const node = n as { text?: string; content?: unknown[] };
    return (node.text ?? "") + (node.content ?? []).map(text).join("");
  };
  for (const n of ((doc?.content as unknown[]) ?? [])) {
    const node = n as { type?: string; attrs?: { level?: number } };
    if (node.type === "heading" && node.attrs?.level === 2) out.push(text(n).trim());
  }
  return out.filter((h) => h !== "");
}

/** Only the hints of live headings, as the server keeps them. */
export const liveHints = (hints: Record<string, string>, headings: string[]): Record<string, string> =>
  Object.fromEntries(headings.filter((h) => (hints[h] ?? "").trim() !== "").map((h) => [h, hints[h].trim()]));

function Frame({ children, title }: { children: ReactNode; title: string }) {
  const { t } = useT();
  return (
    <section className="templates-page" data-testid="settings-template" aria-label={title}>
      <Crumbs items={editorCrumbs(t, { to: LIST, title: t("templates.title") }, title)} />
      {children}
    </section>
  );
}

/* CL-610.11: a template that does not exist is the shared Notice with a link back to the list; any other failed read is the shared LoadError with Try again (CL-702). */
function TemplateUnavailable({ gone, query }: Readonly<{ gone: boolean; query: { isError: boolean; refetch: () => unknown } }>) {
  const { t } = useT();
  if (!gone) return <LoadError query={query} what={t("templates.editor.loadError")} />;
  return <Notice title={t("templates.notFound.title")} text={t("templates.editor.notFound")} way={{ label: t("templates.notFound.back"), to: LIST }} alert={false} />;
}

function Editor({ start, onReload }: { start: TemplateFull | null; onReload: () => void }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const navigate = useNavigate();
  const types = useProjectTypes();
  const create = useCreateTemplate();
  const save = useSaveTemplate(start?.name ?? "");
  const archive = useArchiveTemplate(start?.name ?? "");
  const restore = useRestoreTemplate(start?.name ?? "");
  const [name, setName] = useState(start?.name ?? "");
  const [label, setLabel] = useState(start?.label ?? "");
  const [kinds, setKinds] = useState<TicketTemplate["kinds"]>(start?.kinds ?? []);
  const [body, setBody] = useState<RichDoc>(start ? { v: 1, profile: "ticket", doc: start.body.doc } : EMPTY_RICH_DOC);
  const [hints, setHints] = useState<Record<string, string>>(start?.hints ?? {});
  const [problem, setProblem] = useState<"conflict" | "exists" | null>(null);
  const [assigned, setAssigned] = useState<string[]>([]);
  const headings = useMemo(() => headingsOf(body.doc), [body]);
  const typeLabel = (id: string) => types.find((x) => x.id === id)?.label ?? id;
  const busy = create.isPending || save.isPending || archive.isPending || restore.isPending;
  const nameBad = start === null && name !== "" && !NAME.test(name);
  const canSave = label.trim() !== "" && (start !== null || NAME.test(name)) && !busy;

  function submit() {
    setProblem(null);
    const payload = { label: label.trim(), kinds, body: { v: 1 as const, profile: "ticket" as const, doc: body.doc }, hints: liveHints(hints, headings) };
    if (start === null) {
      create.mutate({ name, ...payload }, {
        onSuccess: (res) => { toast(t("templates.editor.created")); navigate(`${LIST}/${encodeURIComponent(res.template.name)}`, { replace: true }); },
        onError: (e) => (isCode(e, "exists") ? setProblem("exists") : toastError(e)),
      });
      return;
    }
    save.mutate({ version: start.version, ...payload }, {
      onSuccess: () => toast(t("templates.editor.saved")),
      onError: (e) => (isCode(e, "version_conflict") ? setProblem("conflict") : toastError(e)),
    });
  }

  function doArchive() {
    setAssigned([]);
    archive.mutate(undefined, {
      onSuccess: () => { toast(t("templates.archived")); onReload(); },
      onError: (e) => (isCode(e, "template_assigned") ? setAssigned(assignedTypes(e)) : toastError(e)),
    });
  }

  if (!isAdmin) {
    return (
      <Card as="section" aria-label={t("templates.editor.body")}>
        <Card.Header title={start?.label ?? ""} />
        <Card.Body>
          <p className="subtle">{t("templates.readOnly")}</p>
          <ol data-testid="template-sections">
            {(start?.sections ?? []).map((s) => <li key={s.id}>{s.title}{s.hint ? <span className="subtle"> {s.hint}</span> : null}</li>)}
          </ol>
        </Card.Body>
      </Card>
    );
  }

  return (
    <>
      <Card as="section" aria-label={t("templates.editor.page")}>
        <Card.Body>
          <div className="stack template-form">
            {start === null ? (
              <Field label={t("templates.editor.name")} value={name} maxLength={40} onChange={(e) => setName(e.target.value)} hint={t("templates.editor.nameHint")}
                error={nameBad ? t("templates.editor.nameHint") : problem === "exists" ? t("templates.editor.exists") : undefined} data-testid="template-name" />
            ) : null}
            <Field label={t("templates.editor.label")} value={label} maxLength={40} onChange={(e) => setLabel(e.target.value)} data-testid="template-label" />
            <fieldset className="template-kinds">
              <legend className="label">{t("templates.editor.kinds")}</legend>
              {KINDS.map((k) => (
                <Field key={k} control="checkbox" label={t(`kind.${k}`)} checked={kinds.includes(k)}
                  onChange={(e) => setKinds((cur) => (e.target.checked ? [...cur, k] : cur.filter((x) => x !== k)))} />
              ))}
            </fieldset>
            <div>
              <div className="label">{t("templates.editor.body")}</div>
              <p className="subtle">{t("templates.editor.bodyHint")}</p>
              <RichTextEditor profile="ticket" value={body} onChange={setBody} attachments={false} sectionHints={liveHints(hints, headings)} placeholder={t("templates.editor.placeholder")} />
            </div>
          </div>
        </Card.Body>
      </Card>
      <Card as="section" aria-label={t("templates.editor.hints")} data-testid="template-hints">
        <Card.Header title={t("templates.editor.hints")} />
        <Card.Body>
          <div className="template-hints">
            <p className="subtle">{t("templates.editor.hintsIntro")}</p>
            {headings.length === 0 ? <p className="subtle">{t("templates.editor.hintsNone")}</p> : null}
            {headings.map((h) => (
              <Field key={h} label={t("templates.editor.hintFor", { title: h })} value={hints[h] ?? ""} maxLength={160} onChange={(e) => setHints((cur) => ({ ...cur, [h]: e.target.value }))} />
            ))}
          </div>
        </Card.Body>
      </Card>
      {problem === "conflict" ? (
        <p className="template-notice" role="alert" data-testid="template-conflict">
          {t("templates.editor.conflict")}
          <Button onClick={onReload}>{t("templates.editor.reload")}</Button>
        </p>
      ) : null}
      <div className="cluster template-actions">
        <Button variant="primary" onClick={submit} disabled={!canSave} data-testid="template-save">{start === null ? t("templates.editor.create") : t("templates.editor.save")}</Button>
        {start ? <span className="subtle">{t("templates.editor.version", { n: start.version })}{start.revisions.length > 0 ? ` · ${t("templates.editor.revisions", { n: start.revisions.length })}` : ""}</span> : null}
      </div>
      {start ? (
        <Card as="section" aria-label={start.archived ? t("templates.editor.restoreTitle") : t("templates.editor.archiveTitle")}>
          <Card.Header title={start.archived ? t("templates.editor.restoreTitle") : t("templates.editor.archiveTitle")} />
          <Card.Body>
            {start.archived ? (
              <Button onClick={() => restore.mutate(undefined, { onSuccess: onReload, onError: toastError })} disabled={busy}>{t("templates.editor.restore")}</Button>
            ) : (
              <div className="stack template-form">
                <p className="subtle">{t("templates.editor.archiveText")}</p>
                {assigned.length > 0 ? <p role="alert" data-testid="template-assigned">{t("templates.editor.assigned", { types: assigned.map(typeLabel).join(", ") })}</p> : null}
                <div><Button variant="danger" onClick={doArchive} disabled={busy} data-testid="template-archive">{t("templates.editor.archive")}</Button></div>
              </div>
            )}
          </Card.Body>
        </Card>
      ) : null}
    </>
  );
}

export default function SettingsProjectTemplatePage() {
  const { t } = useT();
  const { name = "" } = useParams();
  const fresh = name === "new";
  const found = useTemplate(fresh ? "" : name);
  const [reloads, setReloads] = useState(0);
  const title = fresh ? t("templates.editor.new") : t("templates.editor.page");

  if (fresh) return <Frame title={title}><Editor key="new" start={null} onReload={() => undefined} /></Frame>;
  if (found.isError) {
    const gone = found.error instanceof ApiError && found.error.status === 404;
    return <Frame title={title}><TemplateUnavailable gone={gone} query={found} /></Frame>;
  }
  if (!found.data) return <Frame title={title}><p role="status">{t("common.loading")}</p></Frame>;
  const template = found.data.template;
  /* keyed by the version and a reload counter: a saved or reloaded template starts the form again from what the server holds */
  return (
    <Frame title={title}>
      <Editor key={`${template.version}:${template.archived}:${reloads}`} start={template} onReload={() => { void found.refetch().then(() => setReloads((n) => n + 1)); }} />
    </Frame>
  );
}
