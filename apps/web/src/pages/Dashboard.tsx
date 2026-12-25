/* Dashboard (PLAN §9): quick ask, waiting on you, recent activity. */
import { ActivityFeed } from "../components/dashboard/ActivityFeed";
import { QuickAsk } from "../components/dashboard/QuickAsk";
import { OnboardingNotice } from "../components/dashboard/OnboardingNotice";
import { useWaiting } from "../api/dashboard";
import { WaitingList } from "../components/dashboard/WaitingList";
import { NotRunningLeads, useNotRunningLeads } from "../components/agents/LeadStart";
import { StalledList } from "../components/watchdog/StalledList";
import { IntakeWaiting, useIntakeWaiting } from "../intake/Waiting";
import { CheckTrouble } from "../plugins/CheckTrouble";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import { useSession } from "../state/session";
import HomePhone from "../mobile/pages/Home";
import "../components/board/board.css";
import "../components/dashboard/dashboard.css";
import { formatDayLong } from "../lib/time";

/* CL-474: under 40rem the phone view (src/mobile) shows Home; the desktop page below is unchanged. */
export default function DashboardPage() {
  return usePageLayout() ? <HomePhone /> : <DesktopDashboard />;
}

function DesktopDashboard() {
  const { t } = useT();
  const { principal, isAdmin } = useSession();
  const waiting = useWaiting().data?.tickets.length;
  const notRunning = useNotRunningLeads();
  const intake = useIntakeWaiting();
  const name = principal?.displayName ?? "";
  const hour = new Date().getHours();
  const greeting = hour < 12 ? t("dashboard.greeting.morning", { name }) : hour < 18 ? t("dashboard.greeting.afternoon", { name }) : t("dashboard.greeting.evening", { name });
  const summary = waiting === undefined ? "" : waiting === 0 ? (intake.length ? "" : t("dashboard.waiting.none")) : t(waiting === 1 ? "dashboard.waiting.one" : "dashboard.waiting.other", { n: waiting });
  return (
    <main data-testid="page-dashboard">
      <div className="page page-dash">
        <header>
          <p className="eyebrow">{formatDayLong()}</p>
          <h1 className="page-title dash-title">{greeting}</h1>
          {summary && <p className="page-sub">{summary}</p>}
          <IntakeWaiting />
        </header>
        <OnboardingNotice admin={isAdmin} />
        <CheckTrouble link />
        <NotRunningLeads leads={notRunning} />
        <div className="dash">
          <QuickAsk />
          <div className="dash-side">
            <WaitingList />
            <StalledList enabled={isAdmin} />
          </div>
          <ActivityFeed />
        </div>
      </div>
    </main>
  );
}
