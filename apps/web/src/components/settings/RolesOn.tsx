/* The owner puts the project roles on Log, and from there turns them on (CL-853). It shows the one next step: Log while they are off, On while they are on Log.
   Off has a block of its own (RolesOff), which waits for nothing here. While they are off and something is open that only people can say is done, there is
   nothing the owner can do about it, so it shows nothing. Primitives only. */
import { useState } from "react";
import { ApiError } from "../../api/client";
import { surelyRefused, useRolesReady, useRolesTurn } from "../../api/rolesSwitch";
import { useT } from "../../i18n";
import { AgentDialog } from "../agents/ActionDialog";
import { Button, Card } from "../primitives";
import { useToast } from "../Toast";

const why = (error: unknown, t: ReturnType<typeof useT>["t"]) =>
  error instanceof ApiError && (error.code === "version_conflict" || error.code === "conflict") ? t("rolesOn.changed") : surelyRefused(error) ?? t("rolesOn.unsure");

export function RolesOn() {
  const { t } = useT();
  const { toast } = useToast();
  const { data, isPending, isError } = useRolesReady();
  const turn = useRolesTurn();
  /** What the owner saw when the question was opened: a refetch behind it never changes what is confirmed. */
  const [asking, setAsking] = useState<{ to: "log" | "on"; revision: number } | null>(null);
  if (isPending) return null;
  const said = turn.error ? <p role="alert">{why(turn.error, t)}</p> : null;
  if (isError) return <Card as="section" data-testid="roles-on"><Card.Body className="stack">{said}<p role="alert">{t("rolesOn.loadError")}</p></Card.Body></Card>;
  const { position, revision } = data;
  if (position !== "off" && position !== "log") return null;
  const to = position === "off" ? "log" : "on";
  const missing = data.missing.filter((m) => to === "on" || m.holds === "log");
  // What the server sees stands first and open: the owner can often do something about it. What waits for people folds in under it.
  const seen = missing.filter((m) => !m.people), open = seen.length > 0 ? seen : missing, folded = seen.length > 0 ? missing.filter((m) => m.people) : [];
  if (to === "log" && missing.some((m) => m.people)) return null;
  return (
    <Card as="section" aria-labelledby="roles-on-title" data-testid="roles-on">
      <Card.Header title={t(`rolesOn.${to}.title`)} titleId="roles-on-title" />
      <Card.Body className="stack">
        <p>{t(`rolesOn.${to}.what`)}</p>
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
            <Button variant="primary" wrap disabled={turn.isPending} onClick={() => { turn.reset(); setAsking({ to, revision }); }}>{t(`rolesOn.${to}.go`)}</Button>
          </div>
        ) : null}
        {said}
      </Card.Body>
      {asking ? (
        <AgentDialog title={t(`rolesOn.${asking.to}.ask`)} onClose={() => setAsking(null)}>
          <div className="stack">
            <p>{t(`rolesOn.${asking.to}.after`)}</p>
            {asking.to === "on" ? <p>{t("rolesOn.on.outside")}</p> : null}
            <div className="notice-actions">
              <Button variant="primary" onClick={() => { const body = asking; setAsking(null); turn.mutate(body, { onSuccess: () => toast(t(`rolesOn.${body.to}.done`)) }); }}>{t(`rolesOn.${asking.to}.go`)}</Button>
              <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
            </div>
          </div>
        </AgentDialog>
      ) : null}
    </Card>
  );
}
