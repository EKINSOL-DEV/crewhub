/* CL-822: navigate with the real wizard, project form and query cache. Only the HTTP replies are fixtures. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { api, ApiError } from "../api/client";
import { keys } from "../api/keys";
import OnboardingPage from "./Onboarding";
import SettingsProjectPage from "./SettingsProject";
import SettingsProjectNewPage from "./SettingsProjectNew";

const session = { isAdmin: true, isOwner: true, isDesktop: true };
vi.mock("../state/session", () => ({ useSession: () => session }));
vi.mock("../api/session", () => ({ useAuthed: () => true }));

const lead = { id: "lead", displayName: "Lead", role: "lead", disabled: false, herdrSession: "default" };
const root = "/Users/owner/Work/mac-proof";
const project = { slug: "mac-proof", name: "Mac Proof", lead, rootFolder: root, archivedAt: null };
const other = { ...project, slug: "earlier", name: "Earlier project" };
const command = "~/.local/bin/crewhub doctor --report";
const fromSetup = "?from=setup&project=mac-proof";
const projectStep = "/onboarding?step=project&project=mac-proof";
const directLine = '"/opt/Crew Hub/bin/python" "/opt/Crew Hub/crewhub.py" doctor --report';

function Location() {
  const { pathname, search } = useLocation();
  return <span data-testid="url">{pathname}{search}</span>;
}

function page(path: string, options: { existing?: boolean; command?: { file: string; state?: string; line?: string | null } } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const state = { created: options.existing ?? false, folder: "unchecked", reported: false, projectDone: false };
  const get = vi.spyOn(api, "get").mockImplementation(async (url) => {
    switch (url) {
      case "/api/desktop/command": return options.command ?? { file: "ok", state: "ours", line: directLine };
      case "/api/setup/status": return { needsSetup: false, leadChosen: true };
      case "/api/onboarding": return { steps: [
        { step: "tools", state: "pending", facts: { ready: false, missing: [state.reported ? "herdr_missing" : "no_report"] } },
        { step: "project", state: state.projectDone ? "done" : "pending", facts: { ready: state.created, missing: state.created ? [] : ["no_project"] } },
        { step: "tutorial", state: "pending", facts: { ready: false, missing: ["no_run"] } },
      ] };
      case "/api/tutorial": return { run: null };
      case "/api/tools": return { machine: state.reported ? { id: "lab", receivedAt: new Date().toISOString(), tools: [] } : null };
      case "/api/projects": return { projects: state.created ? [other, project] : [] };
      case "/api/projects/mac-proof": return { project };
      case "/api/agents": return { agents: [lead], agentHome: "/Users/owner" };
      case "/api/projects/key-check?key=MAC": return { valid: true, reserved: false, taken: false };
      case "/api/project-types": return { types: [] };
      case "/api/features/global/bubbles": return { feature: { value: false } };
      case "/api/projects/mac-proof/start": return { start: null };
      case "/api/projects/mac-proof/folders": return {
        folders: [{ role: "root", path: root, state: state.folder, problem: state.folder === "problem" ? "missing" : null, observedAt: null }],
      };
      default: throw new Error(`Unexpected GET ${url}`);
    }
  });
  const post = vi.spyOn(api, "post").mockImplementation(async () => {
    state.created = true;
    return { project };
  });
  const put = vi.spyOn(api, "put").mockImplementation(async (url) => {
    if (url === "/api/onboarding/steps/project" && state.created) {
      state.projectDone = true;
      return { step: { step: "project", state: "done" } };
    }
    throw new ApiError(409, "step_not_ready", "No report", { missing: ["no_report"] });
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <Location />
        <Routes>
          <Route path="/onboarding" element={<OnboardingPage />} />
          <Route path="/settings/projects/new" element={<SettingsProjectNewPage />} />
          <Route path="/settings/projects/:slug" element={<SettingsProjectPage />}>
            <Route index element={<p>General settings</p>} />
            <Route path="lead" element={<p>Lead settings</p>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { client, get, post, put, state };
}
afterEach(() => { cleanup(); vi.restoreAllMocks(); session.isDesktop = true; });

async function create() {
  fireEvent.change(await screen.findByLabelText("Name"), { target: { value: project.name } });
  fireEvent.change(screen.getByLabelText("Project code"), { target: { value: "MAC" } });
  await waitFor(() => expect(screen.getByLabelText("Root folder")).toHaveValue(root));
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  fireEvent.change(await screen.findByLabelText("Agent"), { target: { value: lead.id } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  fireEvent.click(screen.getByRole("button", { name: "Create project" }));
  await screen.findByText("Mac Proof was created");
}

it("returns to the first-project step immediately, with folder guidance and a fresh report on demand", async () => {
  const { state, post, put } = page("/onboarding?step=project");
  const start = await screen.findByRole("link", { name: "Create the first project" });
  expect(start).toHaveAttribute("href", "/settings/projects/new?from=setup");
  fireEvent.click(start);
  await create();
  expect(post).toHaveBeenCalledWith("/api/projects", { name: "Mac Proof", key: "MAC", slug: "mac-proof", rootFolder: root, leadId: "lead" });
  expect(await screen.findByDisplayValue(command)).toBeInTheDocument();
  const back = screen.getByRole("link", { name: "Back to setup" });
  expect(back).toHaveAttribute("href", projectStep);
  await waitFor(() => expect(screen.getByTestId("url")).toHaveTextContent(`/settings/projects/new${fromSetup}&created=1`));
  fireEvent.click(back);
  expect(await screen.findByText(/Mac Proof is ready for tickets/)).toBeInTheDocument();
  await waitFor(() => expect(screen.getByText("Not checked yet")).toBeInTheDocument());
  state.folder = "problem";
  fireEvent.click(screen.getByRole("button", { name: "Refresh report" }));
  expect(await screen.findByText(/In Finder or your file manager/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Edit project folders" })).toHaveAttribute("href", `/settings/projects/mac-proof${fromSetup}`);
  expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled();
  state.folder = "ok";
  fireEvent.click(screen.getByRole("button", { name: "Refresh report" }));
  expect(await screen.findByText("Fine on the computer")).toBeInTheDocument();
  expect(screen.queryByText(/In Finder or your file manager/)).toBeNull();
  expect(put).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  await screen.findByTestId("step-body-tutorial");
  expect(put).toHaveBeenCalledExactlyOnceWith("/api/onboarding/steps/project", { state: "done" });
  expect(state.projectDone).toBe(true);
  await waitFor(() => expect(screen.getByTestId("url")).toHaveTextContent("/onboarding?step=tutorial&project=mac-proof"));
  fireEvent.click(screen.getByRole("button", { name: "Back" }));
  await screen.findByText(/Mac Proof is ready for tickets/);
  await waitFor(() => expect(screen.getByTestId("step-body-project")).toHaveAttribute("data-state", "done"));
});

it("keeps the selected project after reopening the success URL, changing settings pages and cancelling another project", async () => {
  page(`/settings/projects/new${fromSetup}&created=1`, { existing: true });
  await screen.findByText(/Mac Proof is ready for tickets/);
  await waitFor(() => expect(screen.getByTestId("url")).toHaveTextContent(projectStep));
  fireEvent.click(await screen.findByRole("link", { name: "Edit project folders" }));
  await screen.findByText("General settings");
  const side = screen.getByRole("link", { name: "Lead and work session" });
  expect(side).toHaveAttribute("href", `/settings/projects/mac-proof/lead${fromSetup}`);
  fireEvent.click(side);
  await screen.findByText("Lead settings");
  expect(screen.getByRole("link", { name: "General" })).toHaveAttribute("href", `/settings/projects/mac-proof${fromSetup}`);
  fireEvent.click(screen.getByRole("link", { name: "Back to setup" }));
  await screen.findByText(/Mac Proof is ready for tickets/);
  fireEvent.click(screen.getByRole("link", { name: "Create another project" }));
  expect(await screen.findByRole("link", { name: "Cancel" })).toHaveAttribute("href", projectStep);
});

it.each(["foreign", "dead_wrapper"])("shows one verified line on the computer step with a %s wrapper", async (state) => {
  page("/onboarding?step=tools", { command: { file: "ok", state, line: directLine } });
  expect(await screen.findByDisplayValue(directLine)).toBeInTheDocument();
  expect(screen.queryByDisplayValue(command)).toBeNull();
});

it("uses the service's complete line for the selected project's folder check after a reload", async () => {
  page(projectStep, { existing: true, command: { file: "ok", state: "foreign", line: directLine } });
  await screen.findByText(/Mac Proof is ready for tickets/);
  expect(await screen.findByDisplayValue(directLine)).toBeInTheDocument();
  expect(screen.queryByDisplayValue(command)).toBeNull();
});

it("withholds the wrapper when its command cannot be verified", async () => {
  page(projectStep, { existing: true, command: { file: "unreadable" } });
  await screen.findByText(/could not verify the local command/);
  expect(screen.queryByDisplayValue(command)).toBeNull();
});

it("keeps the normal doctor line on a server without querying desktop commands", async () => {
  session.isDesktop = false;
  const { get } = page("/onboarding?step=tools");
  expect(await screen.findByDisplayValue("crewhub doctor --report")).toBeInTheDocument();
  expect(get).not.toHaveBeenCalledWith("/api/desktop/command");
});

it("keeps the normal project actions when creation started outside setup", async () => {
  page("/settings/projects/new");
  await create();
  expect(screen.queryByRole("link", { name: "Back to setup" })).toBeNull();
  expect(screen.getByRole("button", { name: "Open the board" })).toBeEnabled();
});

it("replaces a refused Continue reason when the computer reports a different missing requirement", async () => {
  const { client, state } = page("/onboarding?step=tools");
  expect(await screen.findByDisplayValue(command)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByTestId("step-refused")).toHaveTextContent("has not reported yet");
  state.reported = true;
  await act(async () => { await client.invalidateQueries({ queryKey: keys.tools }); });
  await waitFor(() => expect(screen.getByTestId("step-not-ready")).toHaveTextContent(/herdr/));
  expect(screen.queryByText(/has not reported yet/)).toBeNull();
});
