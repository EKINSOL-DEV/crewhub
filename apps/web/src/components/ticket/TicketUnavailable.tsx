/* CL-610.11: what the ticket page says when its ticket is gone (404) or could not be read: the shared Notice, with the way on that fits. Gone gets a link to the dashboard (a ticket
   belongs to no list page); a failed read gets "Try again", which only asks for the same GET again (never a write). */
import { useT } from "../../i18n";
import { Notice } from "../Notice";

export function TicketUnavailable({ missing, onRetry }: Readonly<{ missing: boolean; onRetry: () => void }>) {
  const { t } = useT();
  const gone = { title: t("ticket.notFound"), text: t("ticket.notFoundText"), way: { label: t("board.notFound.back"), to: "/" } };
  const failed = { title: t("ticket.loadFailed"), text: t("ticket.loadFailedText"), way: { label: t("ticket.retry"), onClick: onRetry } };
  return <Notice heading alert={!missing} {...(missing ? gone : failed)} />;
}
