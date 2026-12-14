/* CL-393: the hourly ticket check's line on the board ("Ticket check: 3 to look at", CL-344) and the findings one click away: a folding Card
   (variant accordion) whose rows are a ticket-key link Chip and the server's plain sentence. The report is installation-wide: a project's board
   shows (and counts) only the findings whose ticket belongs to that project (the server names it on each finding). Admins and agents read the
   route; a member sees nothing. Primitives only; the finding sentences are the server's (the same words as the comment it may post). */
import { useConsistency } from "../../api/notices";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Card, Chip } from "../primitives";
import "./ticketCheck.css";
import { Time } from "../Time";

export function TicketCheckLine({ slug }: { slug: string }) {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { data } = useConsistency(isAdmin);
  if (!isAdmin || !data) return null;
  if (data.at === null) return <p className="hint ticket-check-line" data-testid="ticket-check-line">{t("ticketCheck.notRun")}</p>;
  const mine = data.findings.filter((f) => f.project === slug);
  if (mine.length === 0) return <p className="hint ticket-check-line" data-testid="ticket-check-line">{t("ticketCheck.clean")}</p>;
  return (
    <Card variant="accordion" className="ticket-check" data-testid="ticket-check-line">
      <Card.Summary>{t(mine.length === 1 ? "ticketCheck.one" : "ticketCheck.many", { count: mine.length })}</Card.Summary>
      <Card.Body>
        <ul className="list ticket-check-list">
          {mine.map((f) => (
            <li key={`${f.ticket}:${f.code}`} className="ticket-check-row">
              <Chip.Link type="ticket" to={`/t/${encodeURIComponent(f.key)}`} linkKey={f.key} />
              <span className="ticket-check-text">{f.text}</span>
            </li>
          ))}
        </ul>
        <p className="hint">{t("ticketCheck.when")} <Time iso={data.at} />. {t("ticketCheck.reportOnly")}</p>
      </Card.Body>
    </Card>
  );
}
