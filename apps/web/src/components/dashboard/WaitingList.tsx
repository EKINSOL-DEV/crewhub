/* "Waiting on you" on the dashboard: the five newest waits of GET /api/me/waiting (the server's order: the newest wait first, CL-707), and "View all" to /waiting. */
import { Link } from "react-router-dom";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { useProjectsAuthed } from "../board/queries";
import { Button, Card, Chip } from "../primitives";
import { useTicketContext, useWaiting } from "../../api/dashboard";
import { Time } from "../Time";

export const DASHBOARD_WAITING = 5;

export function WaitingList() {
  const { t } = useT();
  const waiting = useWaiting();
  const projects = useProjectsAuthed().data?.projects ?? [];
  const all = waiting.data?.tickets ?? [];
  const tickets = all.slice(0, DASHBOARD_WAITING);
  /* The time of a row is when the wait began, as on the Waiting page (the ticket's own update until the context arrives). */
  const context = new Map(useTicketContext(tickets.map((k) => k.id)).data?.items.map((c) => [c.ticketId, c]));
  return (
    <Card as="section" id="waiting" aria-labelledby="waiting-title">
      <Card.Header
        title={<>{t("waiting.title")} {all.length ? <span className="badge badge-accent" data-testid="waiting-count">{all.length}</span> : null}</>}
        titleId="waiting-title"
        action={<Button variant="ghost" size="sm" to="/waiting">{t("waiting.viewAll")}</Button>}
      />
      {waiting.isPending ? <Card.State role="status">{t("common.loading")}</Card.State> : null}
      {waiting.isError ? <Card.State role="alert">{t("waiting.loadError")}</Card.State> : null}
      {waiting.isSuccess && all.length === 0 ? <Card.State>{t("waiting.empty")}</Card.State> : null}
      <ul className="list" data-testid="waiting-list">
        {tickets.map((k) => (
          <li key={k.id}>
            <Link className="row" to={`/t/${k.key}`}>
              <span className="row-hide-sm"><Chip.Priority value={k.priority} bare /></span>
              <Chip.Status value={k.status} iconOnly />
              <span className="row-title">
                {k.title}
                <span className="row-sub">{k.key} · {projects.find((p) => p.slug === k.project.slug)?.name ?? k.project.key}</span>
              </span>
              <span className="row-hide-sm">{k.assignee ? <Avatar kind={k.assignee.kind} name={k.assignee.displayName} /> : null}</span>
              <Time className="row-meta" iso={context.get(k.id)?.waitingSince ?? k.updatedAt} kind="age" />
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
