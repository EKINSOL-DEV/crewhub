/* The owner puts the project roles on Log, and from there turns them on (CL-853). It shows the one next step: Log while they are off, On while they are on Log.
   Off has a block of its own (RolesOff), which waits for nothing here. While they are off and something is open that only people can say is done, there is
   nothing the owner can do about it, so it shows nothing. Primitives only. */
import { useState } from "react";
import { ApiError } from "../../api/client";
import { useRolesReady, useRolesTurn } from "../../api/rolesSwitch";
import { useT } from "../../i18n";
import { AgentDialog } from "../agents/ActionDialog";
import { Button, Card } from "../primitives";
import { useToast } from "../Toast";

/** What the server refused was surely not saved: then its own sentence. No answer, or a fault of the server: nobody knows. */
function why(error: unknown, t: ReturnType<typeof useT>["t"]) {
  if (!(error instanceof ApiError)) return t("rolesOn.unsure");
  if (error.code === "version_conflict" || error.code === "conflict") return t("rolesOn.changed");
  return (error.status >= 400 && error.status < 500) || error.code === "unavailable" ? error.message : t("rolesOn.unsure");
}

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
  if (to === "log" && missing.some((m) => m.people)) return null;
  return (
    <Card as="section" aria-labelledby="roles-on-title" data-testid="roles-on">
      <Card.Header title={t(`rolesOn.${to}.title`)} titleId="roles-on-title" />
      <Card.Body className="stack">
        <p>{t(`rolesOn.${to}.what`)}</p>
        {missing.length > 0 ? (
          <>
            <p>{t("rolesOn.missing")}</p>
            <ul>{missing.map((m) => <li key={m.id}>{m.sentence}</li>)}</ul>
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
          <p>{t(`rolesOn.${asking.to}.after`)}</p>
          {asking.to === "on" ? <p>{t("rolesOn.on.outside")}</p> : null}
          <div className="notice-actions">
            <Button variant="primary" onClick={() => { const body = asking; setAsking(null); turn.mutate(body, { onSuccess: () => toast(t(`rolesOn.${body.to}.done`)) }); }}>{t(`rolesOn.${asking.to}.go`)}</Button>
            <Button onClick={() => setAsking(null)}>{t("common.cancel")}</Button>
          </div>
        </AgentDialog>
      ) : null}
    </Card>
  );
}
