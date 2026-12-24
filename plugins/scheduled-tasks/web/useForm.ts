/* The state of the scheduled-task form (CL-497 S6/S7), one hook for the desktop page and the phone page: the draft, the template or the saved task it is filled from, the leads it may name, the
   server's own refusals, a 409, and Save (POST, or PUT with the version read). Chrome (the project header, the app bar) and the fields' layout are the callers'. */
import {
  ApiError, isConflict, type ScheduledProduce, type ScheduledTaskBody, type ScheduledTaskOut, type ScheduleSpec, useEffect, useNavigate, useParams, useProjectLeads, useProjectState,
  useSearchParams, useSession, useState, useT, useToast,
} from "@crewhub/plugin-sdk/pages";
import { scheduledTiming } from "./shared";
import { useCreateScheduledTask, usePutScheduledTask, useScheduledTasks } from "./api";
import { scheduleOf, TEMPLATES } from "./words";

const TEMPLATE_NAME = { daily: "scheduled.template.daily.name", weekly: "scheduled.template.weekly.name", stalled: "scheduled.template.stalled.name", release: "scheduled.template.release.name" } as const;
const TEMPLATE_TEXT = { daily: "scheduled.template.daily.instruction", weekly: "scheduled.template.weekly.instruction", stalled: "scheduled.template.stalled.instruction", release: "scheduled.template.release.instruction" } as const;
export const LEAD = "@lead";
export const BUILDER = "builder:"; /* a task of a builder lane (dev-N) is `builder:<lane>` (S5c) */
export const BUILDER_OPTION = "__builder";

export interface Draft { name: string; agent: string; instruction: string; schedule: ScheduleSpec; mayProduce: ScheduledProduce[]; state: "draft" | "on" | "off" }
const emptyDraft = (): Draft => ({ name: "", agent: LEAD, instruction: "", schedule: scheduleOf("weekdays"), mayProduce: [], state: "draft" });

const messagesOf = (e: unknown): string[] => {
  const found = e instanceof ApiError ? (e.detail as { errors?: { message?: string }[] } | null)?.errors : undefined;
  return (found ?? []).map((x) => x.message ?? "").filter((m) => m !== "");
};

/** The place of a removed agent starts empty (CL-953), so that a person chooses who does it now, also when a new agent has the name. */
export const agentToStart = (task: Pick<ScheduledTaskOut, "agent" | "agentRemoved">) => (task.agentRemoved?.name === task.agent ? "" : task.agent);

export function useScheduledForm() {
  const { t } = useT();
  const { slug = "", id = "" } = useParams();
  const [params] = useSearchParams();
  const editing = id !== "";
  const navigate = useNavigate();
  const { isAdmin } = useSession();
  const { toast, toastError } = useToast();
  const project = useProjectState(slug);
  const list = useScheduledTasks(slug);
  const leads = useProjectLeads(slug, isAdmin);
  const create = useCreateScheduledTask(slug);
  const put = usePutScheduledTask(slug);
  const stored = editing ? list.data?.tasks.find((x) => x.id === id) : undefined;
  const timing = scheduledTiming(t, list.data);
  const [draft, setDraft] = useState<Draft>(emptyDraft);
  const [filled, setFilled] = useState<string | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [conflict, setConflict] = useState(false);
  const readOnly = !isAdmin || project.state !== "active";

  /* A new task starts from a template when the link names one; an edit fills the form once from the saved task. */
  useEffect(() => {
    if (!editing) {
      const tpl = TEMPLATES.find((x) => x.id === params.get("template"));
      if (tpl && filled !== `tpl:${tpl.id}`) {
        setDraft({ ...emptyDraft(), name: t(TEMPLATE_NAME[tpl.id]), instruction: t(TEMPLATE_TEXT[tpl.id]), schedule: tpl.schedule, mayProduce: tpl.mayProduce.filter((p) => p !== "chat") });
        setFilled(`tpl:${tpl.id}`);
      }
    } else if (stored && filled !== `${stored.id}:${stored.version}` && !conflict) {
      setDraft({ name: stored.name, agent: agentToStart(stored), instruction: stored.instruction, schedule: stored.schedule, mayProduce: stored.mayProduce.filter((p) => p !== "chat"), state: stored.state === "on" || stored.state === "off" ? stored.state : "draft" });
      setFilled(`${stored.id}:${stored.version}`);
    }
  }, [editing, params, stored, filled, conflict, t]);

  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const body: ScheduledTaskBody = { name: draft.name.trim(), state: draft.state, agent: draft.agent, instruction: draft.instruction, schedule: draft.schedule, mayProduce: draft.mayProduce };
  const saving = create.isPending || put.isPending;
  const done = () => { toast(t("scheduled.form.saved")); navigate(`/p/${slug}/scheduled`); };
  const failed = (e: unknown) => {
    if (isConflict(e)) setConflict(true);
    else if (messagesOf(e).length > 0) setProblems(messagesOf(e));
    else toastError(e);
  };
  function save() {
    setProblems([]);
    setConflict(false);
    if (editing && stored) put.mutate({ id, body, version: stored.version }, { onSuccess: done, onError: failed });
    else create.mutate(body, { onSuccess: done, onError: failed });
  }
  const agentChoices = [{ id: LEAD, label: t("scheduled.form.agent.lead") }, ...leads];
  const isBuilder = draft.agent.startsWith(BUILDER);
  const known = isBuilder || agentChoices.some((a) => a.id === draft.agent);
  /* A builder run reads and finishes with a summary: it makes nothing, so the choices are cleared and off. */
  const pickAgent = (value: string) =>
    setDraft((d) => (value === BUILDER_OPTION ? { ...d, agent: BUILDER, mayProduce: [] } : { ...d, agent: value }));
  const heading = readOnly && editing ? t("scheduled.form.view") : editing ? t("scheduled.form.edit") : t("scheduled.form.new");
  const gone = editing && !!list.data && !stored;
  const canSave = !readOnly && !saving && draft.agent !== "" && draft.name.trim() !== "" && draft.instruction.trim() !== "";
  return { slug, editing, project, list, stored, timing, draft, set, setDraft, problems, conflict, readOnly, saving, save, canSave, agentChoices, isBuilder, known, pickAgent, heading, gone };
}
export type ScheduledForm = ReturnType<typeof useScheduledForm>;
