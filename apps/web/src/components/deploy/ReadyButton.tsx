/* "Mark ready for deploy" / "Back to In progress" on a ticket (CL-128): a person's button, only on a project with the deploy feature on
   and only for an In progress ticket (or one already marked). The refusal of the server is shown as its own message. */
import type { Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Button } from "../primitives";
import { useDeployFeature } from "../../api/deploys";
import { useReadyForDeploy } from "./queries";
import "./deploy.css";

export function ReadyButton({ ticket, disabled = false }: { ticket: Ticket; disabled?: boolean }) {
  const { t } = useT();
  const { principal } = useSession();
  const feature = useDeployFeature(ticket.project.slug);
  const ready = useReadyForDeploy();
  const marked = ticket.readyForDeploy === true;
  if (principal?.kind !== "user" || !feature.enabled || ticket.archivedAt) return null;
  if (!marked && ticket.status !== "in_progress") return null;
  return (
    <Button
      size="sm"
      className="ticket-ready"
      disabled={disabled || ready.isPending}
      title={marked ? undefined : t("deploy.markHint")}
      data-testid="act-ready"
      onClick={() => ready.mutate({ id: ticket.id, key: ticket.key, slug: ticket.project.slug, version: ticket.version, ready: !marked })}
    >
      {marked ? t("deploy.unmark") : t("deploy.mark")}
    </Button>
  );
}
