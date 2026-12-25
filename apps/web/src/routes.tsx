/* The route table of PLAN §9; the wiring of every page stays here. */
import { Navigate, type RouteObject } from "react-router-dom";
import { SettingsTerminalsPage } from "./pages/SettingsTerminals";
import { IntakePage } from "./intake/IntakePage";
import { INTAKE_ROUTE } from "./intake/navigation";
import AppShell from "./components/AppShell";
import ArchivePage from "./pages/Archive";
import BoardPage from "./pages/Board";
import DashboardPage from "./pages/Dashboard";
import ListPage from "./pages/List";
import LoginPage from "./pages/Login";
import MilestonePage from "./pages/Milestone";
import MilestonesPage from "./pages/Milestones";
import NewTicketPage from "./pages/NewTicket";
import NotFoundPage from "./pages/NotFound";
import OnboardingPage from "./pages/Onboarding";
import OverviewPage from "./pages/Overview";
import PluginTabPage from "./pages/PluginTab";
import ReleasePage from "./pages/Release";
import ReportsPage, { NewReportPage, ReportPage } from "./pages/Reports";
import ReleasesPage from "./pages/Releases";
import StartPage from "./pages/Start";
import SetupPage from "./pages/Setup";
import SettingsLayout from "./components/settings/SettingsLayout";
import SettingsAgentPage from "./pages/SettingsAgent";
import SettingsAgentsPage, { SettingsAgentsLimitsPage, SettingsAgentsRolesPage } from "./pages/SettingsAgents";
import SettingsFeaturesPage from "./pages/SettingsFeatures";
import SettingsGeneralPage from "./pages/SettingsGeneral";
import { BuiltinPage } from "./plugins/builtinPages";
import SettingsSide from "./components/settings/SettingsSide";
import SettingsIndexPage from "./pages/SettingsIndex";
import { AGENTS_SIDE, NOTIFICATIONS_SIDE, PROFILE_SIDE, PROJECTS_SIDE } from "./components/settings/sideMenus";
import { SettingsAlertsPage, SettingsDndPage, SettingsNotificationsPage, SettingsTroubleshootingPage } from "./pages/SettingsNotifications";
import { SettingsAppearancePage, SettingsPasswordPage, SettingsProfilePage } from "./pages/SettingsProfile";
import SettingsProjectPage, { ProjectDangerPage, ProjectFeaturesPage, ProjectGeneralPage, ProjectHistoryPage, ProjectLabelsPage, ProjectLeadPage, ProjectReposPage, ProjectRolesPage, ProjectRulesPage } from "./pages/SettingsProject";
import SettingsSetupPage from "./pages/SettingsSetup";
import SettingsJobsPage from "./pages/SettingsJobs";
import SettingsComputersPage from "./pages/SettingsComputers";
import SettingsPluginsPage from "./pages/SettingsPlugins";
import SettingsProjectNewPage from "./pages/SettingsProjectNew";
import SettingsProjectsHome from "./pages/SettingsProjectsHome";
import SettingsProjectTemplatePage from "./pages/SettingsProjectTemplate";
import SettingsProjectTemplatesPage from "./pages/SettingsProjectTemplates";
import SettingsProjectTypesPage from "./pages/SettingsProjectTypes";
import SettingsProjectTypePage from "./pages/SettingsProjectType";
import SettingsUsersPage from "./pages/SettingsUsers";
import RouteError from "./pages/RouteError";
import TeamPage from "./pages/Team";
import TicketPage from "./pages/Ticket";
import WaitingPage from "./pages/Waiting";

/* /login and /setup are outside the shell; every other route renders inside the layout route (AppShell).
   CL-610.10: a page that throws shows RouteError instead of the router's developer screen. The shell's pages sit in one pathless route that carries it, so the error
   stands INSIDE the shell (the bars and the menu stay); the routes outside the shell, and the shell itself, carry it too. */
const onError = <RouteError />;
export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage />, errorElement: onError },
  { path: "/setup", element: <SetupPage />, errorElement: onError },
  { path: "/start", element: <StartPage />, errorElement: onError },
  {
    element: <AppShell />,
    errorElement: onError,
    children: [{ errorElement: onError, children: [
      { path: "/", element: <DashboardPage /> },
      { path: "/p/:slug", element: <BoardPage /> },
      { path: "/p/:slug/overview", element: <OverviewPage /> },
      { path: "/p/:slug/reports", element: <ReportsPage /> },
      { path: "/p/:slug/reports/new", element: <NewReportPage /> },
      { path: "/p/:slug/reports/:number", element: <ReportPage /> },
      { path: "/p/:slug/list", element: <ListPage /> },
      { path: "/p/:slug/milestones", element: <MilestonesPage /> },
      { path: "/p/:slug/milestones/:ref", element: <MilestonePage /> },
      { path: "/p/:slug/archive", element: <ArchivePage /> },
      { path: "/p/:slug/automations", element: <BuiltinPage id="automations" page="list" /> },
      { path: "/p/:slug/automations/new", element: <BuiltinPage id="automations" page="builder" /> },
      { path: "/p/:slug/automations/:id/edit", element: <BuiltinPage id="automations" page="builder" /> },
      { path: INTAKE_ROUTE, element: <IntakePage /> },
      { path: "/p/:slug/scheduled", element: <BuiltinPage id="scheduled-tasks" page="list" /> },
      { path: "/p/:slug/scheduled/new", element: <BuiltinPage id="scheduled-tasks" page="form" /> },
      { path: "/p/:slug/scheduled/:id", element: <BuiltinPage id="scheduled-tasks" page="task" /> },
      { path: "/p/:slug/scheduled/:id/edit", element: <BuiltinPage id="scheduled-tasks" page="form" /> },
      { path: "/p/:slug/threads", element: <BuiltinPage id="threads" page="list" /> },
      { path: "/p/:slug/threads/new", element: <BuiltinPage id="threads" page="new" /> },
      { path: "/p/:slug/threads/:id", element: <BuiltinPage id="threads" page="thread" /> },
      { path: "/p/:slug/releases", element: <ReleasesPage /> },
      { path: "/p/:slug/releases/:id", element: <ReleasePage /> },
      { path: "/p/:slug/x/:plugin/:tab", element: <PluginTabPage /> },
      { path: "/t/:ref", element: <TicketPage /> },
      { path: "/new", element: <NewTicketPage /> },
      { path: "/onboarding", element: <OnboardingPage /> },
      {
        path: "/settings",
        element: <SettingsLayout />,
        children: [
          { index: true, element: <SettingsIndexPage /> },
          {
            path: "profile",
            element: <SettingsSide defs={PROFILE_SIDE} label="settings.side.profilePages" testId="settings-side-profile" phoneFlat />,
            children: [
              { index: true, element: <SettingsProfilePage /> },
              { path: "appearance", element: <SettingsAppearancePage /> },
              { path: "password", element: <SettingsPasswordPage /> },
              { path: "terminals", element: <SettingsTerminalsPage /> },
            ],
          },
          {
            path: "notifications",
            element: <SettingsSide defs={NOTIFICATIONS_SIDE} label="settings.side.notificationPages" testId="settings-side-notifications" phoneFlat />,
            children: [
              { index: true, element: <SettingsNotificationsPage /> },
              { path: "troubleshooting", element: <SettingsTroubleshootingPage /> },
              { path: "alerts", element: <SettingsAlertsPage /> },
              { path: "dnd", element: <SettingsDndPage /> },
            ],
          },
          { path: "general", element: <SettingsGeneralPage /> },
          { path: "users", element: <SettingsUsersPage /> },
          { path: "features", element: <SettingsFeaturesPage /> },
          {
            path: "agents",
            children: [
              {
                element: <SettingsSide defs={AGENTS_SIDE} label="settings.side.agentPages" testId="settings-side-agents" />,
                children: [
                  { index: true, element: <SettingsAgentsPage /> },
                  { path: "section/limits", element: <SettingsAgentsLimitsPage /> },
                  { path: "section/roles", element: <SettingsAgentsRolesPage /> },
                ],
              },
              { path: ":name", element: <SettingsAgentPage /> },
            ],
          },
          {
            path: "projects",
            children: [
              {
                element: <SettingsSide defs={PROJECTS_SIDE} label="settings.side.projectsPages" testId="settings-side-projects" phoneTabs />,
                children: [
                  { index: true, element: <SettingsProjectsHome /> },
                  { path: "section/types", element: <SettingsProjectTypesPage /> },
                  { path: "section/types/:id", element: <SettingsProjectTypePage /> },
                  { path: "section/templates", element: <SettingsProjectTemplatesPage /> },
                  { path: "section/templates/:name", element: <SettingsProjectTemplatePage /> },
                ],
              },
              { path: "new", element: <SettingsProjectNewPage /> },
              {
                path: ":slug",
                element: <SettingsProjectPage />,
                children: [
                  { index: true, element: <ProjectGeneralPage /> },
                  { path: "lead", element: <ProjectLeadPage /> },
                  { path: "repos", element: <ProjectReposPage /> },
                  { path: "roles", element: <ProjectRolesPage /> },
                  { path: "features", element: <ProjectFeaturesPage /> },
                  { path: "rules", element: <ProjectRulesPage /> },
                  { path: "labels", element: <ProjectLabelsPage /> },
                  { path: "history", element: <ProjectHistoryPage /> },
                  { path: "danger", element: <ProjectDangerPage /> },
                ],
              },
            ],
          },
          { path: "plugins", element: <SettingsPluginsPage /> },
          { path: "computers", element: <SettingsComputersPage /> },
          { path: "tools", element: <Navigate to="/settings/computers" replace /> },
          { path: "jobs", element: <SettingsJobsPage /> },
          { path: "setup", element: <SettingsSetupPage /> },
        ],
      },
      { path: "/waiting", element: <WaitingPage /> },
      { path: "/team", element: <TeamPage /> },
      { path: "*", element: <NotFoundPage /> },
    ] }],
  },
];
