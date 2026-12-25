/* The owner puts the project roles on Log, and from there turns them on (CL-853). It shows the one next step: Log while they are off, On while they are on Log,
   and back to Log while they are on.
   Off has a block of its own (RolesOff), which waits for nothing here. While they are off and something is open that only people can say is done, there is
   nothing the owner can do about it, so it shows nothing. Primitives only. */
import { useState } from "react";
import { ApiError } from "../../api/client";
import { useGlobalFeature } from "../../api/features";
import { surelyRefused, useRolesReady, useRolesTurn } from "../../api/rolesSwitch";
import { useT } from "../../i18n";
import { AgentDialog } from "../agents/ActionDialog";
import { Button, Card } from "../primitives";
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

export function RolesOn() {
  const { t } = useT();
  const { toast } = useToast();
  const { data, isPending, isError } = useRolesReady();
  const turn = useRolesTurn();
  /** What the owner saw when the question was opened: a refetch behind it never changes what is confirmed. */
  const [asking, setAsking] = useState<{ step: Step; revision: number } | null>(null);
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
  return (
    <Card as="section" aria-labelledby="roles-on-title" data-testid="roles-on">
      <Card.Header title={t(`rolesOn.${step}.title`)} titleId="roles-on-title" />
      <Card.Body className="stack">
        <p>{t(`rolesOn.${step}.what`)}</p>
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
              <Button variant="primary" onClick={() => { const { step: asked, revision: seen } = asking; setAsking(null); turn.mutate({ to: asked === "on" ? "on" : "log", revision: seen }, { onSuccess: () => toast(t(asked === "on" ? "rolesOn.on.done" : "rolesOn.log.done")) }); }}>{t(`rolesOn.${asking.step}.go`)}</Button>
              <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
            </div>
          </div>
        </AgentDialog>
      ) : null}
    </Card>
  );
}
