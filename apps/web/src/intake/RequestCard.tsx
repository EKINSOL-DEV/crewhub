import type { Ticket } from "../api/types";
import { useTicketRequest } from "../api/tickets";
import { Card, Chip } from "../components/primitives";
import { Time } from "../components/Time";
import { useT } from "../i18n";
import { Erase, ErasedText, Gone } from "./Erase";
import { FileLinks } from "./Files";
import "./intake.css";

/** What a person from outside asked, on the ticket it became: for everybody who can open the ticket. Never an internal note, a class or a reason. */
export function RequestCard({ ticket }: { ticket: Ticket }) {
  const { t } = useT();
  const request = useTicketRequest(ticket.key, ticket.fromOutside && !ticket.parentKey);
  if (request.isError) return <p className="block" role="status">{t("intake.request.unavailable")}</p>;
  if (!request.data?.messages.length) return null;
  const { messages, title, unchanged, gone, erase } = request.data;
  return <Card as="section" className="block" aria-labelledby="request-title" data-testid="request-card">
    <Card.Header title={t("intake.request.title")} titleId="request-title" headingLevel={2} />
    <Card.Body className="stack intake-view">
      <Gone gone={gone} />
      {messages.map((said, i) => <div key={i} className="intake-line">
        <div className="cluster">
          <strong>{said.author}</strong>
          {said.fromOutside && <Chip>{t("intake.request.outside")}</Chip>}
          <span className="muted"><Time iso={said.at} /></span>
        </div>
        {i === 0 && title && <strong>{title}</strong>}
        {i === 0 && unchanged ? <p className="muted">{t("intake.request.same")}</p> : said.body ? <p className="intake-message">{said.body}</p> : <ErasedText />}
        <FileLinks files={said.files} />
      </div>)}
      <Erase key={erase?.revision} at={erase} files={messages.flatMap((said) => said.files)} ticket={ticket.key} erased={messages.every((said) => !said.body)} link={false} />
    </Card.Body>
  </Card>;
}
