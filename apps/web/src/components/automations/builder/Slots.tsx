/* The When / For / Then parts of the builder (CL-312 S3). Only the closed choices of `GET /api/automations/schema` are offered (the server's validator decides again); agents are the
   project's own valid leads or "@lead". An error the validator names with a `path` is shown next to the part it names. */
import type { AutomationAction, AutomationErrorItem, AutomationSchema, AutomationWhen } from "../../../api/types";
import { Button, Field } from "../../primitives";
import { useT } from "../../../i18n";
import type { Draft } from "./draft";

export interface AgentChoice { id: string; label: string }

const errorsAt = (errors: AutomationErrorItem[], prefix: string) => errors.filter((e) => e.path === prefix || e.path.startsWith(`${prefix}.`) || e.path.startsWith(`${prefix}[`));
const first = (errors: AutomationErrorItem[], prefix: string): string | undefined => errorsAt(errors, prefix)[0]?.message;

/** `only` draws one of the three parts (the phone shows one per step); absent, all three. */
export type SlotName = "when" | "for" | "then";

export function Slots({ draft, setDraft, schema, agents, errors, readOnly, only }: {
  draft: Draft; setDraft: (d: Draft) => void; schema: AutomationSchema; agents: AgentChoice[]; errors: AutomationErrorItem[]; readOnly: boolean; only?: SlotName;
}) {
  const { t } = useT();
  const lim = schema.limits;
  const whenTypes = schema.whenTypes.map((w) => w.id);
  const set = (patch: Partial<Draft>) => setDraft({ ...draft, ...patch });
  const setWhen = (type: string) => set({ when: (type === "" ? null : type === "moved" ? { type: "moved", from: null, to: schema.movedTo[0] } : type === "quiet" ? { type: "quiet", in: "in_progress", minutes: 60 } : { type }) as AutomationWhen | null });
  const moved = draft.when?.type === "moved" ? draft.when : null;
  const quiet = draft.when?.type === "quiet" ? draft.when : null;
  const setAction = (i: number, a: AutomationAction) => set({ actions: draft.actions.map((x, j) => (j === i ? a : x)) });
  const newAction = (type: string): AutomationAction => (type === "add_label" ? { type, label: "" } : type === "send_to" ? { type, agent: "" } : type === "ask_person" ? { type, person: "@creator", question: "" } : type === "add_checklist" ? { type, items: [""] } : type === "write_report" ? { type, title: "", summary: "" } : { type: "ask", agent: "", instruction: "" });
  const agentOptions = [<option key="" value="">{t("automations.builder.action.agent.choose")}</option>, ...[{ id: "@lead", label: t("automations.agent.lead") }, ...agents].map((a) => <option key={a.id} value={a.id}>{a.label}</option>)];
  const known = (id: string) => id === "" || id === "@lead" || agents.some((a) => a.id === id);
  const kindOf = (x: AutomationAction["type"]) => schema.actionTypes.some((a) => a.id === x);
  return (
    <div className="stack builder-slots">
      {only && only !== "when" ? null : <fieldset className="builder-slot" disabled={readOnly} data-slot="when">
        <legend className="label">{t("automations.builder.slot.when")}</legend>
        <Field control="select" label={t("automations.builder.when.type")} value={draft.when?.type ?? ""} onChange={(e) => setWhen(e.target.value)} error={first(errors, "when")}>
          <option value="">{t("automations.builder.when.choose")}</option>
          {whenTypes.map((w) => <option key={w} value={w}>{t(`automations.when.${w}`)}</option>)}
        </Field>
        {moved ? (
          <div className="builder-pair">
            <Field control="select" label={t("automations.builder.when.from")} value={moved.from ?? ""} onChange={(e) => set({ when: { ...moved, from: (e.target.value || null) as typeof moved.from } })}>
              <option value="">{t("automations.builder.when.any")}</option>
              {schema.statuses.map((s) => <option key={s} value={s}>{t(`status.${s}`)}</option>)}
            </Field>
            <Field control="select" label={t("automations.builder.when.to")} value={moved.to} onChange={(e) => set({ when: { ...moved, to: e.target.value as typeof moved.to } })}>
              {schema.movedTo.map((s) => <option key={s} value={s}>{t(`status.${s}`)}</option>)}
            </Field>
          </div>
        ) : null}
        {quiet ? (
          <div className="builder-pair">
            <Field control="select" label={t("automations.builder.when.in")} value={quiet.in} onChange={(e) => set({ when: { ...quiet, in: e.target.value as typeof quiet.in } })} error={first(errors, "when.in")}>
              {["planned", "in_progress", "review"].map((s) => <option key={s} value={s}>{t(`status.${s}`)}</option>)}
            </Field>
            <Field label={t("automations.builder.when.minutes")} value={String(quiet.minutes)} onChange={(e) => set({ when: { ...quiet, minutes: Number(e.target.value) || 0 } })} error={first(errors, "when.minutes")} />
          </div>
        ) : null}
      </fieldset>}

      {only && only !== "for" ? null : <fieldset className="builder-slot" disabled={readOnly} data-slot="for">
        <legend className="label">{t("automations.builder.slot.for")}</legend>
        <div className="builder-pair">
          <Field control="select" label={t("automations.builder.filter.kind")} value={draft.filters.kind ?? ""} onChange={(e) => set({ filters: { ...draft.filters, kind: (e.target.value || undefined) as never } })}>
            <option value="">{t("automations.builder.filter.any")}</option>
            {schema.kinds.map((k) => <option key={k} value={k}>{t(`kind.${k}`)}</option>)}
          </Field>
          <Field control="select" label={t("automations.builder.filter.priority")} value={draft.filters.priority ?? ""} onChange={(e) => set({ filters: { ...draft.filters, priority: (e.target.value || undefined) as never } })}>
            <option value="">{t("automations.builder.filter.any")}</option>
            {schema.priorities.map((p) => <option key={p} value={p}>{t(`priority.${p}`)}</option>)}
          </Field>
        </div>
        <div className="builder-pair">
          <Field label={t("automations.builder.filter.label")} value={draft.filters.label ?? ""} maxLength={lim.labelMax} onChange={(e) => set({ filters: { ...draft.filters, label: e.target.value || undefined } })} error={first(errors, "filters.label")} />
          <Field control="select" label={t("automations.builder.filter.madeBy")} value={draft.filters.madeBy && "kind" in draft.filters.madeBy ? draft.filters.madeBy.kind : ""} onChange={(e) => set({ filters: { ...draft.filters, madeBy: e.target.value ? { kind: e.target.value as "user" | "agent" } : undefined } })}>
            <option value="">{t("automations.builder.filter.any")}</option>
            <option value="user">{t("automations.builder.madeBy.user")}</option>
            <option value="agent">{t("automations.builder.madeBy.agent")}</option>
          </Field>
        </div>
        <Field label={t("automations.builder.filter.template")} value={draft.filters.template ?? ""} maxLength={40} onChange={(e) => set({ filters: { ...draft.filters, template: e.target.value || undefined } })} error={first(errors, "filters.template")} />
        {errorsAt(errors, "filters").filter((e) => e.path !== "filters.label" && e.path !== "filters.template").map((e) => <p key={e.path + e.code} className="err-line" role="alert">{e.message}</p>)}
      </fieldset>}

      {only && only !== "then" ? null : <fieldset className="builder-slot" disabled={readOnly} data-slot="then">
        <legend className="label">{t("automations.builder.slot.then")}</legend>
        {draft.actions.map((a, i) => (
          <div key={i} className="builder-action" data-action={i}>
            <Field control="select" label={t("automations.builder.action.type")} value={a.type} onChange={(e) => setAction(i, newAction(e.target.value))}>
              {schema.actionTypes.map((x) => <option key={x.id} value={x.id}>{t(`automations.builder.action.${x.id}`)}</option>)}
              {kindOf(a.type) ? null : <option value={a.type}>{a.type}</option>}
            </Field>
            {a.type === "add_label" ? (
              <Field label={t("automations.builder.action.label")} value={a.label} maxLength={lim.labelMax} onChange={(e) => setAction(i, { ...a, label: e.target.value })} error={first(errors, `actions[${i}].label`)} />
            ) : a.type === "add_checklist" ? (
              <>
                <Field label={t("automations.builder.action.checklistTitle")} value={a.title ?? ""} maxLength={lim.checklistTitleMax} onChange={(e) => setAction(i, { ...a, title: e.target.value || undefined })} error={first(errors, `actions[${i}].title`)} />
                <Field control="textarea" rows={4} label={t("automations.builder.action.checklistItems", { max: lim.checklistItemsMax ?? 8 })} value={a.items.join("\n")} onChange={(e) => setAction(i, { ...a, items: e.target.value.split("\n") })} error={first(errors, `actions[${i}].items`)} />
              </>
            ) : a.type === "write_report" ? (
              <>
                <Field label={t("automations.builder.action.reportTitle")} value={a.title} maxLength={lim.reportTitleMax ?? 120} onChange={(e) => setAction(i, { ...a, title: e.target.value })} error={first(errors, `actions[${i}].title`)} />
                <Field control="textarea" rows={2} label={t("automations.builder.action.reportSummary")} value={a.summary} maxLength={lim.reportSummaryMax ?? 280} onChange={(e) => setAction(i, { ...a, summary: e.target.value })} error={first(errors, `actions[${i}].summary`)} />
              </>
            ) : a.type === "ask_person" ? (
              <>
                <Field label={t("automations.builder.action.person")} value={a.person} onChange={(e) => setAction(i, { ...a, person: e.target.value })} error={first(errors, `actions[${i}].person`)} />
                <Field control="textarea" rows={2} label={t("automations.builder.action.question")} value={a.question} maxLength={lim.instructionMax} onChange={(e) => setAction(i, { ...a, question: e.target.value })} error={first(errors, `actions[${i}].question`)} />
              </>
            ) : (
              <>
                <Field control="select" label={t("automations.builder.action.agent")} value={a.agent} onChange={(e) => setAction(i, { ...a, agent: e.target.value })} error={first(errors, `actions[${i}].agent`)}>
                  {agentOptions}
                  {known(a.agent) ? null : <option value={a.agent}>{a.agent}</option>}
                </Field>
                {a.type === "ask" ? (
                  <>
                    <Field control="textarea" rows={2} label={t("automations.builder.action.instruction")} value={a.instruction} maxLength={lim.instructionMax} onChange={(e) => setAction(i, { ...a, instruction: e.target.value })} error={first(errors, `actions[${i}].instruction`)} />
                    <Field label={t("automations.builder.action.skill")} value={a.skill ?? ""} onChange={(e) => setAction(i, { ...a, skill: e.target.value || undefined })} error={first(errors, `actions[${i}].skill`)} />
                  </>
                ) : null}
              </>
            )}
            {errorsAt(errors, `actions[${i}]`).filter((e) => !/^actions\[\d+\]\.(label|agent|instruction|skill|person|question|title|items)$/.test(e.path)).map((e) => <p key={e.path + e.code} className="err-line" role="alert">{e.message}</p>)}
            <div><Button size="sm" variant="ghost" onClick={() => set({ actions: draft.actions.filter((_, j) => j !== i) })}>{t("automations.builder.action.remove")}</Button></div>
          </div>
        ))}
        {errors.filter((e) => e.path === "actions").map((e) => <p key={e.code} className="err-line" role="alert">{e.message}</p>)}
        {draft.actions.length < lim.actionsMax ? <div><Button size="sm" onClick={() => set({ actions: [...draft.actions, newAction("ask")] })}>{t("automations.builder.action.add")}</Button></div> : null}
        <Field control="checkbox" label={t("automations.builder.stopAfter")} checked={draft.stopAfter} onChange={(e) => set({ stopAfter: e.target.checked })} />
      </fieldset>}
    </div>
  );
}
