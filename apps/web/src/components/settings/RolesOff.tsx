/* The owner turns the project roles off (CL-853). The way out, so it stands on its own: it reads only where the switch stands, and offers Off also when that
   cannot be read or the question fails. With the roles off there is nothing to do and it shows nothing. Primitives only. */
import { useState } from "react";
import { useGlobalFeature } from "../../api/features";
import { surelyRefused, useRolesOff, useRolesPosition } from "../../api/rolesSwitch";
import { useT } from "../../i18n";
import { AgentDialog } from "../agents/ActionDialog";
import { Button, Card } from "../primitives";
import { useToast } from "../Toast";

const BOUNDARY: Record<string, string> = { off: "rolesOff.after.off", log: "rolesOff.after.log", on: "rolesOff.after.on" };

export function RolesOff() {
  const { t } = useT();
  const { toast } = useToast();
  const { data: position, isPending, isError } = useRolesPosition();
  const boundary = useGlobalFeature("agent_write_boundary").data?.value;
  const off = useRolesOff();
  const [asking, setAsking] = useState(false);
  if (isPending || (position === "off" && !isError)) return null;
  const stands = isError ? "rolesOff.unknown" : position === "on" ? "rolesOff.on" : position === "log" ? "rolesOff.log" : "rolesOff.unreadable";
  return (
    <Card as="section" aria-labelledby="roles-off-title" data-testid="roles-off">
      <Card.Header title={t("rolesOff.title")} titleId="roles-off-title" />
      <Card.Body className="stack">
        <p>{t(stands)}</p>
        <div className="cluster">
          <Button variant="danger" wrap disabled={off.isPending} onClick={() => { off.reset(); setAsking(true); }}>{t("rolesOff.go")}</Button>
        </div>
        {off.error ? <p role="alert">{surelyRefused(off.error) ?? t("rolesOff.unsure")}</p> : null}
      </Card.Body>
      {asking ? (
        <AgentDialog title={t("rolesOff.confirmTitle")} onClose={() => setAsking(false)}>
          <div className="stack">
            <p>{t("rolesOff.confirm")}</p>
            <p>{t(position === "log" && !isError ? "rolesOff.after.stoodOnLog" : BOUNDARY[String(boundary)] ?? "rolesOff.after")}</p>
            {position === "log" && !isError ? null : <><p>{t("rolesOff.intake")}</p><p>{t("rolesOff.checks")}</p></>}
            {position === "on" && !isError ? <p>{t("rolesOff.again")}</p> : null /* on Log they may never have been on */}
            <div className="notice-actions">
              <Button variant="danger" onClick={() => { setAsking(false); off.mutate(undefined, { onSuccess: () => toast(t("rolesOff.done")) }); }}>{t("rolesOff.yes")}</Button>
              <Button onClick={() => setAsking(false)}>{t("common.cancel")}</Button>
            </div>
          </div>
        </AgentDialog>
      ) : null}
    </Card>
  );
}
