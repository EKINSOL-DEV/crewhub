/* /p/:slug/overview (CL-35): what the project is doing. "In progress": its In progress tickets, oldest start first, each with
   the agent on it and its latest status line (workers' lines included); a stall or a wait on a person shows as a chip when
   the ticket carries one. "Recent releases": the last five published, where the project's releases are on. Everything
   refreshes through the events the board, the Progress tab and the releases already follow. */
import { Link, useParams } from "react-router-dom";
import type { TicketCard } from "../api/types";
import { EMPTY_FILTERS } from "../components/board/filters";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { useProjectsAuthed } from "../components/board/queries";
import { useBoard } from "../api/board";
import { lineParts, startOrder } from "../components/overview/order";
import { leadState } from "../components/overview/leadState";
import { useLatestProgress } from "../api/tickets";
import { ProjectLinks } from "../components/overview/ProjectLinks";
import { AgentStatusChip } from "../components/team/AgentStatusChip";
import { useTeam } from "../api/team";
import { Button, Card, Chip } from "../components/primitives";
import { allReleases, releaseName, releasePagePath, releasesPath } from "../components/releases/format";
import { useReleases, useReleasesFeature } from "../api/releases";
import { displayProgress } from "../components/ticket/progress-text";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { ProjectBarOnly } from "../mobile/ProjectBarOnly";
import { useSession } from "../state/session";
import "../components/board/board.css";
import "../components/overview/overview.css";
import { formatAgo } from "../lib/time";
import { Time } from "../components/Time";

function Activity({ card }: { card: TicketCard }) {
  const { t } = useT();
  const { line, ready } = useLatestProgress(card.key);
  const { by, text } = line ? lineParts(line) : { by: "", text: "" };
  return (
    <p className="overview-activity" data-testid="overview-activity">
      <span className="sr-only">{t("overview.activity.label")}: </span>
      {card.agentWorking ? <span className="spinner" role="img" aria-label={t("overview.working", { name: card.assignee?.displayName ?? line?.agent.displayName ?? "" })} /> : null}
      {line ? (
        <>
          <span className="overview-agent">{t("overview.activity.by", { name: by })}</span>
          <span className="overview-line" title={line.text}>
            {displayProgress(text, card.key)}
          </span>
        </>
      ) : ready ? (
        <span className="muted">{t("overview.activity.none")}</span>
      ) : null}
    </p>
  );
}

function Row({ card }: { card: TicketCard }) {
  const { t } = useT();
  const { principal } = useSession();
  const waiting = card.waitingOn;
  return (
    <li>
      <Card className="overview-row" data-key={card.key} data-testid="overview-row">
        <Card.Body>
          <div className="overview-head">
            <Link className="overview-title" to={`/t/${card.key}`}>
              <span className="list-key">{card.key}</span> <span>{card.title}</span>
            </Link>
            <span className="overview-since muted">{t("overview.started", { when: formatAgo(t, card.statusChangedAt ?? card.updatedAt, { kind: "age", sentence: true }) })}</span>
          </div>
          <div className="overview-meta chip-row">
            {card.assignee ? (
              <Chip.Person person={card.assignee} />
            ) : (
              <Chip>{t("overview.unassigned")}</Chip>
            )}
            {card.stall?.state === "attention" ? (
              <Chip.Attention>{t("overview.attention")} · <Time iso={card.stall.quietSince} kind="age" /></Chip.Attention>
            ) : card.stall ? (
              <Chip.Stalled>{t("overview.stalled")} · <Time iso={card.stall.quietSince} kind="age" /></Chip.Stalled>
            ) : null}
            {waiting && card.waitingOnHuman !== false ? (
              <Chip.Waiting me={waiting.id === principal?.id} human={waiting.id !== principal?.id && card.waitingOnHuman === true}>
                {t("overview.waitingOn", { name: waiting.displayName })}
              </Chip.Waiting>
            ) : null}
          </div>
          <Activity card={card} />
        </Card.Body>
      </Card>
    </li>
  );
}

/* CL-535: the project's lead, who and in what state (running / waiting on a question / gone), as the Team page shows it. It only SHOWS: starting and stopping a lead stay on the Team page. */
function Lead({ slug }: { slug: string }) {
  const { t } = useT();
  const projects = useProjectsAuthed();
  const team = useTeam();
  const project = projects.data?.projects.find((p) => p.slug === slug);
  const lead = project?.lead;
  if (!lead) return null;
  /* The agent is told apart by (the project's session, the lead's name), as on the Team page; a lead that cannot be matched for certain shows no state. */
  const state = leadState(team.data, project.herdrSession, lead.id);
  return (
    <section aria-labelledby="ov-lead" data-testid="overview-lead">
      <h2 className="overview-h" id="ov-lead">
        {t("overview.lead")}
      </h2>
      <div className="chip-row">
        <Chip.Person person={lead} />
        {state.kind === "agent" ? <AgentStatusChip status={state.status} /> : state.kind === "gone" ? <Chip>{t("overview.lead.gone")}</Chip> : null}
      </div>
      {project.leadOff ? <p className="hint" data-testid="overview-lead-off">{t("project.lead.off", { name: lead.displayName })}</p> : null}
    </section>
  );
}

function InProgress({ slug }: { slug: string }) {
  const { t } = useT();
  const board = useBoard(slug, EMPTY_FILTERS);
  const cards = startOrder(board.data?.columns.find((c) => c.status === "in_progress")?.tickets ?? []);
  return (
    <section aria-labelledby="ov-progress">
      <h2 className="overview-h" id="ov-progress">
        {t("overview.inProgress")} {board.isSuccess ? <span className="badge">{cards.length}</span> : null}
      </h2>
      {board.isError ? (
        <Card.State role="alert">
          {t("overview.loadError")}
        </Card.State>
      ) : board.isSuccess && cards.length === 0 ? (
        <Card.State data-testid="overview-empty">
          {t("overview.inProgress.empty")}
        </Card.State>
      ) : (
        <ul className="overview-list" aria-label={t("overview.inProgress.list")} data-testid="overview-list">
          {cards.map((c) => (
            <Row key={c.id} card={c} />
          ))}
        </ul>
      )}
    </section>
  );
}

function RecentReleases({ slug }: { slug: string }) {
  const { t } = useT();
  const feature = useReleasesFeature(slug);
  const list = useReleases(slug, feature.enabled);
  if (!feature.enabled) return null; // where releases are off the section is not there at all
  const recent = allReleases(list.data)
    .filter((r) => r.state === "published" && !r.deletedAt)
    .slice(0, 5);
  return (
    <section aria-labelledby="ov-releases" data-testid="overview-releases">
      <h2 className="overview-h" id="ov-releases">
        {t("overview.releases")}
      </h2>
      <Card>
        {recent.length === 0 ? (
          list.isSuccess ? <Card.State>{t("overview.releases.empty")}</Card.State> : null
        ) : (
          <ul className="overview-releases" aria-label={t("overview.releases.list")}>
            {recent.map((r) => (
              <li key={r.id} data-release={r.id}>
                <Link to={releasePagePath(slug, r.id)} className="overview-release-name">
                  {releaseName(t, r)}
                </Link>
                <span className="overview-release-title">{r.title}</span>
                <span className="muted">{t(r.ticketCount === 1 ? "release.tickets.one" : "release.tickets", { n: r.ticketCount })}</span>
                <span className="muted">{r.publishedAt ? t("overview.releases.published", { when: formatAgo(t, r.publishedAt, { sentence: true }) }) : ""}</span>
              </li>
            ))}
          </ul>
        )}
        <Card.Footer>
          <Button variant="link" size="sm" to={releasesPath(slug)}>
            {t("overview.releases.all")}
          </Button>
        </Card.Footer>
      </Card>
    </section>
  );
}

/* CL-474: Overview reads well on a phone and stays as it is; under 40rem only its frame changes: the app bar with the section dropdown replaces the header and the tabs. */
export default function OverviewPage() {
  return <OverviewBody phone={usePageLayout()} />;
}

function OverviewBody({ phone }: { phone: boolean }) {
  const { slug = "" } = useParams();
  const projects = useProjectsAuthed();
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  return (
    <main data-testid="page-overview">
      <div className="page">
        {missing ? (
          <ProjectNotFound />
        ) : (
          <>
            {phone ? <ProjectBarOnly slug={slug} current="overview" /> : <><ProjectTabs slug={slug} search="" current="overview" /></>}
            <div className="overview-grid">
              <Lead slug={slug} />
              <ProjectLinks slug={slug} />
              <InProgress slug={slug} />
              <RecentReleases slug={slug} />
            </div>
          </>
        )}
      </div>
    </main>
  );
}
