/* The fields of the scheduled-task form (CL-497 S6/S7), the same for the desktop page and the phone page; the page brings the chrome and the Save button. */
import type { ScheduleSpec } from "../../api/types";
import { Chip, Field } from "../primitives";
import { useT } from "../../i18n";
import { BUILDER, BUILDER_OPTION, type ScheduledForm } from "./useForm";
import { DAYS, KINDS, scheduleOf, TIMES } from "./words";
import type { ScheduledProduce } from "../../api/types";
import "./scheduled.css";

/* Literal keys (no template), so the i18n key check sees each one. */
const KIND_LABEL = {
  every_minutes: "scheduled.form.kind.every_minutes", every_hours: "scheduled.form.kind.every_hours", daily: "scheduled.form.kind.daily", weekdays: "scheduled.form.kind.weekdays", weekly: "scheduled.form.kind.weekly",
} as const;
const DAY_LABEL = { mon: "scheduled.form.day.mon", tue: "scheduled.form.day.tue", wed: "scheduled.form.day.wed", thu: "scheduled.form.day.thu", fri: "scheduled.form.day.fri", sat: "scheduled.form.day.sat", sun: "scheduled.form.day.sun" } as const;
const PRODUCE: { id: ScheduledProduce; label: string }[] = [
  { id: "ticket", label: "scheduled.produce.ticket" }, { id: "report", label: "scheduled.produce.report" },
];

export function FormFields({ f }: { f: ScheduledForm }) {
  const { t } = useT();
  const { draft, set, readOnly, isBuilder, known, agentChoices, pickAgent, zone } = f;
  const sched = draft.schedule;
  return (
    <>
      <Field label={t("scheduled.form.name")} value={draft.name} maxLength={60} disabled={readOnly} onChange={(e) => set("name", e.target.value)} data-testid="scheduled-name" />
      <Field control="select" label={t("scheduled.form.agent")} hint={isBuilder ? t("scheduled.form.agent.builder.rule") : t("scheduled.form.agent.hint")} value={isBuilder ? BUILDER_OPTION : draft.agent} disabled={readOnly} onChange={(e) => pickAgent(e.target.value)} data-testid="scheduled-agent">
        {known ? null : <option value={draft.agent}>{draft.agent}</option>}
        {agentChoices.map((a) => <option key={a.id} value={a.id}>{a.label}</option>)}
        <option value={BUILDER_OPTION}>{t("scheduled.form.agent.builder")}</option>
      </Field>
      {isBuilder ? (
        <Field label={t("scheduled.form.lane")} hint={t("scheduled.form.lane.hint")} value={draft.agent.slice(BUILDER.length)} maxLength={40} disabled={readOnly}
          onChange={(e) => set("agent", `${BUILDER}${e.target.value.trim().toLowerCase()}`)} data-testid="scheduled-lane" />
      ) : null}
      <fieldset className="scheduled-fieldset">
        <legend className="scheduled-group-title">{t("scheduled.form.schedule")}</legend>
        <div className="scheduled-form-row">
          <Field control="select" label={t("scheduled.form.kind")} value={sched.kind} disabled={readOnly} onChange={(e) => set("schedule", scheduleOf(e.target.value as ScheduleSpec["kind"], sched))} data-testid="scheduled-kind">
            {KINDS.map((k) => <option key={k} value={k}>{t(KIND_LABEL[k])}</option>)}
          </Field>
          {"n" in sched ? (
            <Field type="number" min={1} max={sched.kind === "every_minutes" ? 59 : 24} label={t("scheduled.form.n")} value={sched.n} disabled={readOnly}
              onChange={(e) => set("schedule", { ...sched, n: Math.max(1, Number(e.target.value) || 1) })} data-testid="scheduled-n" />
          ) : null}
          {"day" in sched ? (
            <Field control="select" label={t("scheduled.form.day")} value={sched.day} disabled={readOnly} onChange={(e) => set("schedule", { ...sched, day: e.target.value as (typeof DAYS)[number] })} data-testid="scheduled-day">
              {DAYS.map((d) => <option key={d} value={d}>{t(DAY_LABEL[d])}</option>)}
            </Field>
          ) : null}
          {"at" in sched ? (
            <Field control="select" label={t("scheduled.form.at")} value={sched.at} disabled={readOnly} onChange={(e) => set("schedule", { ...sched, at: e.target.value })} data-testid="scheduled-at">
              {TIMES.map((x) => <option key={x} value={x}>{x}</option>)}
            </Field>
          ) : null}
        </div>
        <p className="scheduled-hint">{t("scheduled.zone", { zone })}</p>
      </fieldset>
      <Field control="textarea" label={t("scheduled.form.instruction")} hint={t("scheduled.form.instruction.hint")} rows={7} maxLength={2000} value={draft.instruction} disabled={readOnly}
        onChange={(e) => set("instruction", e.target.value)} data-testid="scheduled-instruction" />
      <fieldset className="scheduled-produce" aria-label={t("scheduled.form.produce")}>
        <legend className="scheduled-group-title">{t("scheduled.form.produce")}</legend>
        {PRODUCE.map((p) => (
          <Field key={p.id} control="checkbox" label={<Chip>{t(p.label)}</Chip>} aria-label={t(p.label)} checked={draft.mayProduce.includes(p.id)} disabled={readOnly || isBuilder}
            onChange={(e) => set("mayProduce", e.target.checked ? [...draft.mayProduce, p.id] : draft.mayProduce.filter((x) => x !== p.id))} data-testid={`scheduled-produce-${p.id}`} />
        ))}
      </fieldset>
      <p className="scheduled-hint">{isBuilder ? t("scheduled.form.produce.builder") : t("scheduled.form.produce.hint")}</p>
      <Field control="select" label={t("scheduled.form.state")} value={draft.state} disabled={readOnly} onChange={(e) => set("state", e.target.value as typeof draft.state)} data-testid="scheduled-state">
        <option value="draft">{t("scheduled.state.draft")}</option>
        <option value="on">{t("scheduled.state.on")}</option>
        <option value="off">{t("scheduled.state.off")}</option>
      </Field>
    </>
  );
}
