/* CL-286 piece C: the two pickers of where a new lead starts, both a `Field control="select"` (no new component). The session picker lists only what the
   machines' reports say is running, plus "Another name" (a session is made only by your own terminal; this page starts nothing). With no report it is the
   plain text Field it always was. */
import { useTools } from "../../api/tools";
import { useT } from "../../i18n";
import { Field } from "../primitives";
import { ANOTHER, runningSessions, sessionNameOk, WHERE_WORDS, type Where } from "./placement";

/** The running sessions of the machines' reports (admin only: the caller passes `enabled`); `null` while unknown or when nothing reports. */
export function useRunningSessions(enabled: boolean): string[] | null {
  return runningSessions(useTools(enabled).data);
}

export interface SessionValue {
  /** The select's value: a session name, "" (none), or ANOTHER. */
  pick: string;
  /** The typed name (the plain field, or the "Another name" field). */
  name: string;
}

/** The session a pick stands for: the typed name for "Another name" and the plain field, else the picked name. */
export const sessionOf = (v: SessionValue, sessions: string[] | null) => (sessions === null || v.pick === ANOTHER ? v.name.trim() : v.pick);
export const isAnother = (v: SessionValue, sessions: string[] | null) => sessions !== null && v.pick === ANOTHER;
export const sessionProblem = (v: SessionValue, sessions: string[] | null) => (sessions === null || v.pick === ANOTHER) && v.name.trim() !== "" && !sessionNameOk(v.name);

interface SessionPickerProps {
  id: string;
  label: string;
  hint?: string;
  value: SessionValue;
  onChange: (v: SessionValue) => void;
  sessions: string[] | null;
  /** The label of the empty option ("No session of its own"); without it there is none. */
  emptyLabel?: string;
  /** Offer `default` (setup's own default name). */
  withDefault?: boolean;
  disabled?: boolean;
}

export function SessionPicker({ id, label, hint, value, onChange, sessions, emptyLabel, withDefault, disabled }: SessionPickerProps) {
  const { t } = useT();
  const bad = sessionProblem(value, sessions);
  const typed = (
    <Field
      label={sessions === null ? label : t("placement.anotherLabel")}
      id={sessions === null ? id : `${id}-other`}
      value={value.name}
      maxLength={64}
      disabled={disabled}
      onChange={(e) => onChange({ ...value, name: e.target.value })}
      error={bad ? t("placement.nameBad") : undefined}
      hint={sessions === null ? hint : t("placement.anotherHint")}
    />
  );
  if (sessions === null) return typed;
  const listed = new Set([...(withDefault ? ["default"] : []), ...sessions]);
  const extra = value.pick !== "" && value.pick !== ANOTHER && !listed.has(value.pick) ? value.pick : null; // a saved name that is not running now
  return (
    <>
      <Field control="select" label={label} id={id} value={value.pick} disabled={disabled} hint={hint} onChange={(e) => onChange({ pick: e.target.value, name: value.name })}>
        {emptyLabel ? <option value="">{emptyLabel}</option> : null}
        {withDefault ? <option value="default">{t("placement.default")}</option> : null}
        {sessions.filter((s) => !(withDefault && s === "default")).map((s) => <option key={s} value={s}>{s}</option>)}
        {extra ? <option value={extra}>{t("placement.notRunning", { name: extra })}</option> : null}
        <option value={ANOTHER}>{t("placement.another")}</option>
      </Field>
      {value.pick === ANOTHER ? typed : null}
    </>
  );
}

interface WherePickerProps {
  id: string;
  label: string;
  hint?: string;
  value: Where;
  onChange: (w: Where) => void;
  disabled?: boolean;
}

export function WherePicker({ id, label, hint, value, onChange, disabled }: WherePickerProps) {
  const { t } = useT();
  return (
    <Field control="select" label={label} id={id} value={value} disabled={disabled} hint={hint} onChange={(e) => onChange(e.target.value as Where)}>
      {WHERE_WORDS.map((w) => <option key={w} value={w}>{t(`placement.where.${w}`)}</option>)}
    </Field>
  );
}
