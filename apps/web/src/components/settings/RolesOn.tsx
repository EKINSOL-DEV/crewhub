/* The owner puts the project roles on Log, and from there turns them on (CL-853). It shows the one next step: Log while they are off, On while they are on Log,
   and back to Log while they are on. When only the whole day on Log is missing, the owner can choose, in the window of On and with a reason, not to wait for it.
   Off has a block of its own (RolesOff), which waits for nothing here. While they are off and something is open that only people can say is done, there is
   nothing the owner can do about it, so it shows nothing. Primitives only. */
import { useState } from "react";
import { ApiError } from "../../api/client";
import { useGlobalFeature } from "../../api/features";
import { surelyRefused, useRoleCounts, useRolesReady, useRolesTurn, type RolesTurn, type RolesWithoutDay } from "../../api/rolesSwitch";
import { useT } from "../../i18n";
import { formatMomentSentence } from "../../lib/time";
import { AgentDialog } from "../agents/ActionDialog";
import { Button, Card, Field } from "../primitives";
import { useToast } from "../Toast";

const why = (error: unknown, t: ReturnType<typeof useT>["t"]) =>
  error instanceof ApiError && (error.code === "version_conflict" || error.code === "conflict") ? t("rolesOn.changed") : surelyRefused(error) ?? t("rolesOn.unsure");

/** `back`: to Log, from On. The server is asked the same as for `log`. */
type Step = "log" | "on" | "back";
const STEP = { off: "log", log: "on", on: "back" } as const;

/** What the write boundary does after the way back: the sentence of its own setting. Asked only when the window is open. */
function BoundaryAfter() {
  const { t } = useT();
  const value = String(useGlobalFeature("agent_write_boundary").data?.value);
  return <p>{t(value === "off" || value === "log" || value === "on" ? `rolesOff.after.${value}` : "rolesOff.after")}</p>;
}

/** Where the days of Log stand. Not when the roles were never on Log, as after the first start of a new crewhub: then that block is not on this page. */
function DaysHere() {
  const { t } = useT();
  return useRoleCounts().data?.since ? <p>{t("rolesOn.back.days")}</p> : null;
}

/** What Log saw since the click on Log, from what this page asks already. */
function LogSaw({ watchedSince }: { watchedSince: string | null }) {
  const { t, lang } = useT();
  const { data, isPending } = useRoleCounts();
  if (isPending) return null;
  if (!data?.since || data.unreadable || !data.counting) return <p role="alert">{t("rolesOn.early.unknown")}</p>;
  const from = data.since.slice(0, 10), days = data.days.filter((day) => day.day >= from), when = (iso: string) => formatMomentSentence(t, iso, { lang });
  const asked = days.reduce((n, day) => n + day.questions, 0), refused = days.reduce((n, day) => n + day.refused, 0);
  return (
    <>
      <p>{asked === 0 ? t("rolesOn.early.sawNothing", { since: when(data.since) }) : t("rolesOn.early.saw", { since: when(data.since), asked, refused })}</p>
      {watchedSince === null ? null : <p>{Date.parse(watchedSince) > Date.parse(data.since) ? t("rolesOn.early.restarted", { watched: when(watchedSince) }) : t("rolesOn.early.watched")}</p>}
    </>
  );
}

/** On without a whole day on Log. The tick is off at every opening. What still holds it back says itself what to do about it. */
function Early({ without, onGo, onClose }: { without: RolesWithoutDay; onGo: (reason: string) => void; onClose: () => void }) {
  const { t } = useT();
  const [ticked, setTicked] = useState(false);
  const [reason, setReason] = useState("");
  const why = reason.trim();
  if (without.missing.length > 0) return (
    <div className="stack">
      <p>{t("rolesOn.early.blocked")}</p>
      <ul>{without.missing.map((m) => <li key={m.id}>{m.sentence}</li>)}</ul>
    </div>
  );
  return (
    <div className="stack">
      <p>{t("rolesOn.on.after")}</p>
      <p>{t("rolesOn.on.outside")}</p>
      <LogSaw watchedSince={without.watchedSince} />
      <p>{t("rolesOn.early.risk")} {t("rolesOn.early.back")}</p>
      <Field control="checkbox" label={t("rolesOn.early.tick")} checked={ticked} onChange={(e) => setTicked(e.currentTarget.checked)} />
      {ticked ? <Field control="textarea" label={t("rolesOn.early.reason")} hint={t("rolesOn.early.reasonHint")} maxLength={200} rows={2} value={reason} onChange={(e) => setReason(e.currentTarget.value)} /> : null}
      <div className="notice-actions">
        <Button variant="primary" disabled={!ticked || !why} onClick={() => onGo(why)}>{t("rolesOn.on.go")}</Button>
        <Button onClick={onClose}>{t("common.cancel")}</Button>
      </div>
    </div>
  );
}

export function RolesOn() {
  const { t } = useT();
  const { toast } = useToast();
  const { data, isPending, isError } = useRolesReady();
  const turn = useRolesTurn();
  /** What the owner saw when the question was opened: a refetch behind it never changes what is confirmed. */
  const [asking, setAsking] = useState<{ step: Step; revision: number } | null>(null);
  const [early, setEarly] = useState<{ revision: number; without: RolesWithoutDay } | null>(null);
  if (isPending) return null;
  const said = turn.error ? <p role="alert">{why(turn.error, t)}</p> : null;
  if (isError) return <Card as="section" data-testid="roles-on"><Card.Body className="stack">{said}<p role="alert">{t("rolesOn.loadError")}</p></Card.Body></Card>;
  const { position, revision } = data;
  if (position === null) return null;
  const step = STEP[position], to = step === "on" ? "on" : "log";
  const missing = data.missing.filter((m) => to === "on" || m.holds === "log");
  // What the server sees stands first and open: the owner can often do something about it. What waits for people folds in under it.
  const seen = missing.filter((m) => !m.people), open = seen.length > 0 ? seen : missing, folded = seen.length > 0 ? missing.filter((m) => m.people) : [];
  if (to === "log" && missing.some((m) => m.people)) return null;
  // Only the day is missing, or what the time since the click on Log cannot prove: the window says which.
  const without = step === "on" && missing.length > 0 && data.withoutDay?.missing.every((m) => m.id === "since_log") ? data.withoutDay : null;
  const go = (body: RolesTurn) => turn.mutate(body, { onSuccess: () => toast(t(body.to === "on" ? "rolesOn.on.done" : "rolesOn.log.done")) });
  return (
    <Card as="section" aria-labelledby="roles-on-title" data-testid="roles-on">
      <Card.Header title={t(`rolesOn.${step}.title`)} titleId="roles-on-title" />
      <Card.Body className="stack">
        {position === "off" ? <p>{t("rolesOn.off.standard")}</p> : null}
        <p>{t(`rolesOn.${step}.what`)}</p>
        {step === "back" ? <DaysHere /> : null}
        {missing.length > 0 ? (
          <>
            <p>{t("rolesOn.missing")}</p>
            <ul>{open.map((m) => <li key={m.id}>{m.sentence}</li>)}</ul>
            {folded.length > 0 ? (
              <Card variant="accordion">
                <Card.Summary>{t(folded.length === 1 ? "rolesOn.peopleOne" : "rolesOn.people", { n: String(folded.length) })}</Card.Summary>
                <Card.Body><ul>{folded.map((m) => <li key={m.id}>{m.sentence}</li>)}</ul></Card.Body>
              </Card>
            ) : null}
            {without && revision !== null ? (
              <div className="cluster">
                <Button wrap disabled={turn.isPending} onClick={() => { turn.reset(); setEarly({ revision, without }); }}>{t("rolesOn.early.open")}</Button>
              </div>
            ) : null}
          </>
        ) : revision !== null ? (
          <div className="cluster">
            <Button variant={step === "back" ? "default" : "primary"} wrap disabled={turn.isPending} onClick={() => { turn.reset(); setAsking({ step, revision }); }}>{t(`rolesOn.${step}.go`)}</Button>
          </div>
        ) : null}
        {said}
      </Card.Body>
      {asking ? (
        <AgentDialog title={t(`rolesOn.${asking.step}.ask`)} onClose={() => setAsking(null)}>
          <div className="stack">
            <p>{t(`rolesOn.${asking.step}.after`)}</p>
            {asking.step === "on" ? <p>{t("rolesOn.on.outside")}</p> : null}
            {asking.step === "back" ? <><BoundaryAfter /><p>{t("rolesOff.intake")}</p><p>{t("rolesOff.checks")}</p></> : null}
            <div className="notice-actions">
              <Button variant="primary" onClick={() => { const { step: asked, revision: seen } = asking; setAsking(null); go({ to: asked === "on" ? "on" : "log", revision: seen }); }}>{t(`rolesOn.${asking.step}.go`)}</Button>
              <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
            </div>
          </div>
        </AgentDialog>
      ) : null}
      {early ? (
        <AgentDialog title={t("rolesOn.on.ask")} onClose={() => setEarly(null)}>
          <Early without={early.without} onClose={() => setEarly(null)} onGo={(reason) => { setEarly(null); go({ to: "on", revision: early.revision, withoutWholeDay: true, reason }); }} />
        </AgentDialog>
      ) : null}
    </Card>
  );
}
