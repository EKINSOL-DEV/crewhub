/* The edits of a ticket's properties and status (CL-113): every edit sends the `version` the page loaded; a 409 shows the "reload" hint toast. Shared by the property panel and the ticket's actions row (CL-523). */
import type { Kind, Priority, Status, Ticket } from "../../api/types";
import { useT } from "../../i18n";
import { useToast } from "../Toast";
import { useMoveTicket, usePatchTicket } from "../../api/tickets";
import { conflictKeys, useRefreshMilestones } from "../../api/milestones";

export function useTicketEdits(ticketRef: string, ticket: Ticket) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const patch = usePatchTicket(ticketRef);
  const refreshMilestones = useRefreshMilestones(ticket.project.slug);
  const move = useMoveTicket(ticketRef);
  const onError = (e: unknown) => {
    const keys = conflictKeys(e);
    if (keys) toast(t(keys[0]), t(keys[1]));
    else toastError(e);
  };
  const done = () => toast(t("ticket.saved", { key: ticket.key }));
  const milestoneDone = () => {
    done();
    refreshMilestones();
  };
  return {
    busy: patch.isPending || move.isPending,
    patch: (fields: { priority?: Priority; kind?: Kind; assigneeId?: string | null; waitingOnId?: string | null; labels?: string[]; milestoneId?: string | null; held?: false }) =>
      patch.mutate({ version: ticket.version, ...fields }, { onSuccess: "milestoneId" in fields || "held" in fields ? milestoneDone : done, onError }),
    setStatus: (status: Status, closed?: () => void, word?: string | null) =>
      move.mutate({ version: ticket.version, status, afterId: null, ...(word === undefined ? {} : { pluginStatus: word }) }, { onSuccess: () => { done(); closed?.(); }, onError }),
  };
}
