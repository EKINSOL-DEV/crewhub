/* Home on a phone (CL-474 slice 2): what waits on me first, a one-line ask that opens the Inbox chat, then what needs attention and the recent activity.
   The same hooks as the dashboard (waiting, watchdog, activity, the Inbox lead); search and the bell are in the app bar (MobileAppBar). */
import { useNavigate } from "react-router-dom";
import { IntakeWaiting, useIntakeWaiting } from "../../intake/Waiting";
import { CheckTrouble } from "../../plugins/CheckTrouble";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { LoadError } from "../../components/LoadError";
import { Icon } from "../../components/Icon";
import { openChat } from "../../components/bubbles/queries";
import { chatCanOpen, liveLeadOf, useBubblesData, useBubblesFeature } from "../../api/dm";
import { useProjectsAuthed } from "../../components/board/queries";
import { ActivityFeed } from "../../components/dashboard/ActivityFeed";
import { OnboardingNotice } from "../../components/dashboard/OnboardingNotice";
import { GettingStartedCard } from "../../components/guided/GettingStartedCard";
import { DASHBOARD_WAITING } from "../../components/dashboard/WaitingList";
import { useTicketContext, useWaiting } from "../../api/dashboard";
import { Button, Field } from "../../components/primitives";
import { NotRunningLeads, useNotRunningLeads } from "../../components/agents/LeadStart";
import { StalledList } from "../../components/watchdog/StalledList";
import { TicketRow } from "./TicketRow";
import "../../components/board/board.css";
import "../../components/dashboard/dashboard.css";
import "../phone.css";
import { formatAgo, formatDayLong } from "../../lib/time";

const INBOX_KEY = "IN";

export default function HomePhone() {
  const { t } = useT();
  const navigate = useNavigate();
  const { principal, isAdmin } = useSession();
  const waiting = useWaiting();
  const notRunning = useNotRunningLeads();
  const intake = useIntakeWaiting();
  const projects = useProjectsAuthed().data?.projects ?? [];
  const feature = useBubblesFeature(isAdmin);
  const { agents } = useBubblesData();
  const all = waiting.data?.tickets ?? [];
  const shown = all.slice(0, DASHBOARD_WAITING);
  /* The time of a row is when the wait began, as on the Waiting page (the ticket's own update until the context arrives). */
  const context = new Map(useTicketContext(shown.map((k) => k.id)).data?.items.map((c) => [c.ticketId, c]));
  const name = principal?.displayName ?? "";
  const hour = new Date().getHours();
  const greeting = hour < 12 ? t("dashboard.greeting.morning", { name }) : hour < 18 ? t("dashboard.greeting.afternoon", { name }) : t("dashboard.greeting.evening", { name });
  const summary = waiting.data === undefined ? "" : all.length === 0 ? (intake.length ? "" : t("dashboard.waiting.none")) : t(all.length === 1 ? "dashboard.waiting.one" : "dashboard.waiting.other", { n: all.length });
  /* The ask opens the Inbox lead's chat (slice 4 makes that a full screen). Where the chat is not available to this person it opens the new-ticket page instead. */
  const inboxLead = projects.find((p) => p.key === INBOX_KEY)?.lead.id;
  const chatOn = !!inboxLead && chatCanOpen(isAdmin, feature.data, liveLeadOf(agents.data?.agents, inboxLead));
  const ask = () => (chatOn && inboxLead ? openChat(inboxLead) : void navigate("/new"));
  return (
    <main data-testid="page-dashboard">
      <div className="phone-page">
        <header>
          <p className="eyebrow">{formatDayLong()}</p>
          <h1 className="page-title dash-title">{greeting}</h1>
          {summary && <p className="page-sub">{summary}</p>}
          <IntakeWaiting />
        </header>
        <OnboardingNotice admin={isAdmin} />
        <CheckTrouble link />
        <GettingStartedCard layout="card" />
        <NotRunningLeads leads={notRunning} />
        <form className="phone-ask" onSubmit={(e) => { e.preventDefault(); ask(); }}>
          <Field label={t("mobile.ask.label")} hideLabel placeholder={t("mobile.ask.placeholder")} onFocus={ask} autoComplete="off" />
          <Button variant="primary" iconOnly type="submit" icon={<Icon name="arrow-right" />} aria-label={t("mobile.ask.send")} />
        </form>
        <section aria-labelledby="home-waiting">
          <div className="phone-section-head">
            <h2 id="home-waiting">{t("waiting.title")}</h2>
            {all.length ? <Button variant="ghost" size="sm" to="/waiting">{t("mobile.allCount", { n: all.length })}</Button> : null}
          </div>
          <LoadError query={waiting} what={t("waiting.loadError")} />
          {waiting.isSuccess && all.length === 0 ? <p className="phone-empty">{t("waiting.empty")}</p> : null}
          {all.length ? (
            <ul className="phone-list" data-testid="waiting-list">
              {shown.map((k) => (
                <TicketRow key={k.id} ticket={k} project={projects.find((p) => p.slug === k.project.slug)?.name ?? k.project.key} extra={formatAgo(t, context.get(k.id)?.waitingSince ?? k.updatedAt, { kind: "age" })} />
              ))}
            </ul>
          ) : null}
        </section>
        <StalledList enabled={isAdmin} />
        <ActivityFeed />
      </div>
    </main>
  );
}
