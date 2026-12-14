/* The builder's state (CL-312 S3): the draft, the server's validation, the preview and the Save, shared by the page, the phone view and the graph's side panel (CL-496 S2). ONLY the person's Save writes. */
import { useProjectLeads } from "../../../api/agents";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { type AutomationErrorItem, type PreviewOut } from "../../../api/types";
import { useProjectState } from "../../board/ArchivedProject";
import { useProjectsAuthed } from "../../board/queries";
import { useToast } from "../../Toast";
import { useT } from "../../../i18n";
import { useSession } from "../../../state/session";
import { useAgentNames, useAutomationSchema, useAutomations, useCreateAutomation, usePreviewAutomation, usePutAutomation, useValidateAutomation } from "../../../api/automations";
import { isConflict } from "../../../api/errors";
import { draftOf, emptyDraft, ruleOf, sameDraft, type Draft } from "./draft";

/** `seed` is a draft a new automation starts from (an arrow drawn on the graph); `where` puts the builder in a place that is not its own page (the graph's side panel): the automation it edits, and what happens after a Save instead of the navigation back to the list. */
export interface BuilderWhere { slug: string; id: string; onSaved: () => void }

export function useBuilder(where?: BuilderWhere, seed?: Draft) {
  const { t } = useT();
  const params = useParams();
  const slug = where?.slug ?? params.slug ?? "";
  const id = where ? where.id : (params.id ?? "");
  const editing = id !== "";
  const navigate = useNavigate();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const projects = useProjectsAuthed();
  const project = projects.data?.projects.find((p) => p.slug === slug);
  const schema = useAutomationSchema().data?.schema;
  const list = useAutomations(slug);
  const stored = editing ? list.data?.automations.find((a) => a.id === id) : undefined;
  const agents = useProjectLeads(slug, isAdmin);
  const nameOf = useAgentNames(isAdmin);
  const changes = stored?.changeOf ? list.data?.automations.find((a) => a.id === stored.changeOf) : undefined;
  const [draft, setDraft] = useState<Draft>(() => seed ?? emptyDraft());
  const [loaded, setLoaded] = useState<string | null>(null); // the stored version the form was filled from
  const [version, setVersion] = useState(0);
  const [check, setCheck] = useState<{ ok: boolean; errors: AutomationErrorItem[] } | null>(null);
  const [conflict, setConflict] = useState(false);
  const [preview, setPreview] = useState<PreviewOut | null>(null);
  const validate = useValidateAutomation(slug);
  const previewer = usePreviewAutomation(slug);
  const create = useCreateAutomation(slug);
  const put = usePutAutomation(slug);
  /* A member reads; so does everybody on an archived project (and until the project is known to be active): the server refuses the write there. */
  const projectState = useProjectState(slug);
  const viewOnly = !isAdmin;
  const readOnly = viewOnly || projectState.state !== "active";
  const original = useRef<Draft>(seed ?? emptyDraft());

  /* an edit fills the form once from the saved automation (and again when the person asks to load somebody else's version) */
  useEffect(() => {
    if (stored && loaded !== `${stored.id}:${stored.version}` && !conflict) {
      const d = draftOf(stored);
      original.current = d;
      setDraft(d);
      setVersion(stored.version);
      setLoaded(`${stored.id}:${stored.version}`);
    }
  }, [stored, loaded, conflict]);

  /* every change is checked by the server's validator (one validator), a moment after the person stops typing */
  const seq = useRef(0);
  const { mutate: runValidate } = validate;
  useEffect(() => {
    if (readOnly || (editing && !stored)) return;
    const mine = ++seq.current;
    const timer = setTimeout(() => runValidate({ rule: ruleOf(draft), id: editing ? id : undefined }, { onSuccess: (res) => { if (mine === seq.current) setCheck({ ok: res.ok, errors: res.errors }); } }), 350);
    return () => clearTimeout(timer);
  }, [draft, readOnly, editing, stored, id, runValidate]);
  useEffect(() => setPreview(null), [draft]);

  const dirty = !sameDraft(draft, original.current);
  const complete = draft.when !== null && draft.actions.length > 0 && draft.name.trim() !== "";
  const canSave = !readOnly && complete && check?.ok === true && !create.isPending && !put.isPending && !conflict && (!editing || dirty);
  /* an untouched form is not scolded: what the validator says shows once the person has changed something */
  const errors = dirty ? (check?.errors ?? []) : [];

  function save() {
    if (!draft.when) return;
    const body = { name: draft.name.trim(), when: draft.when, filters: draft.filters, actions: draft.actions, stopAfter: draft.stopAfter, state: draft.state };
    const done = () => { toast(t("automations.builder.saved")); if (where) where.onSaved(); else navigate(`/p/${slug}/automations`); };
    if (!editing) return create.mutate(body, { onSuccess: done, onError: toastError });
    if (stored) put.mutate({ id, body: { ...body, position: stored.position, version } }, { onSuccess: done, onError: (e) => (isConflict(e) ? setConflict(true) : toastError(e)) });
  }

  const title = editing ? t(readOnly ? "automations.builder.view" : "automations.builder.edit", { name: stored?.name ?? "" }) : t("automations.builder.new");
  const missing = projectState.state === "missing";
  const tryPreview = () => previewer.mutate({ rule: ruleOf(draft), id: editing ? id : undefined }, { onSuccess: setPreview });
  const reload = () => { setConflict(false); setLoaded(null); void list.refetch(); };
  return {
    t, slug, id, editing, project: project ?? projectState.archived ?? undefined, projectState, viewOnly, schema, list, stored, agents, nameOf, changes, draft, setDraft, check, conflict, preview, previewer, create, put, readOnly, dirty, complete, canSave, errors,
    save, title, missing, tryPreview, reload,
  };
}
