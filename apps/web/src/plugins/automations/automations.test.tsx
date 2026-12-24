/* CL-312 S1b: a member sees the automations and no write control; an owner or admin switches the project and an automation, and each write sends the version that was read. */
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

const session = { isAdmin: false };
const putSettings = vi.fn();
const putOne = vi.fn();
const openProposal = vi.fn();
const declineProposal = vi.fn();
const proposal = {
  ...{ id: "au_000000000009", projectSlug: "acme-press", name: "Tone check", position: 0, state: "proposed", moment: "created", stopAfter: false, version: 1, when: { type: "created" }, filters: {}, actions: [{ type: "add_label", label: "tone" }] },
  createdBy: "reach-lead", createdAt: "t", updatedBy: "reach-lead", updatedAt: "t", deletedAt: null, proposedBy: "reach-lead", reason: "The tone slipped.", changeOf: "au_000000000001",
};
const automation = {
  id: "au_000000000001", projectSlug: "acme-press", name: "Brand voice before Review", position: 0, state: "on", moment: "review", stopAfter: false, version: 3,
  when: { type: "moved", from: "in_progress", to: "review" }, filters: { label: "copy" }, actions: [{ type: "ask", agent: "@lead", instruction: "Check the brand voice." }],
  createdBy: "owner", createdAt: "t", updatedBy: "owner", updatedAt: "t", deletedAt: null, agentRemoved: null as { name: string; again: boolean } | null,
};
vi.mock("../../state/session", () => ({ useSession: () => session }));
vi.mock("../../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../../components/board/ProjectHeader", () => ({ ProjectHeader: () => null, ProjectTabs: () => null }));
vi.mock("../../components/board/ArchivedProject", () => ({ useProjectState: () => ({ state: "active", archived: null, retry: () => undefined }), ArchivedBanner: () => null, ProjectLookupError: () => null }));
vi.mock("../../api/projectTypes", () => ({ useProjectTypes: () => [] }));
vi.mock("../../api/automations", () => ({ useAgentNames: () => (id: string) => (id === "reach-lead" ? "Reach Lead" : id) }));
vi.mock("@plugins/automations/web/api", async (original) => ({
  ...(await original<typeof import("@plugins/automations/web/api")>()),
  useAutomationSchema: () => ({ data: undefined }),
  useAutomationRecovery: () => ({ isError: false, data: undefined }),
  useDismissMissed: () => ({ mutate: vi.fn(), isPending: false }),
  useProjectDrafts: () => ({ data: undefined }),
  useInstallDrafts: () => ({ mutate: vi.fn(), isPending: false }),
  useOpenProposal: () => ({ mutate: openProposal, isPending: false }),
  useDeclineProposal: () => ({ mutate: declineProposal, isPending: false }),
  useAutomations: () => ({ isPending: false, isError: false, data: { automations: [automation], proposals: [proposal], settings: { enabled: true, version: 5, updatedBy: "owner", updatedAt: "t" } } }),
  usePutAutomationSettings: () => ({ mutate: putSettings, isPending: false }),
  usePutAutomation: () => ({ mutate: putOne, isPending: false }),
  useDeleteAutomation: () => ({ mutate: vi.fn(), isPending: false }),
}));

import { BuiltinPage } from "../builtinPages";

afterEach(cleanup);
const open = () => render(<MemoryRouter initialEntries={["/p/acme-press/automations?view=list"]}><Routes><Route path="/p/:slug/automations" element={<BuiltinPage id="automations" page="list" />} /></Routes></MemoryRouter>);

it("a member reads and changes nothing; an admin's switches send the version that was read", async () => {
  session.isAdmin = false;
  open();
  expect(screen.getByText(/When a ticket moves from In progress to Review, it has the label copy, ask the project's lead/)).toBeInTheDocument();
  expect(screen.getByTestId("automations-switch-readonly")).toHaveTextContent("Automations of this project: On");
  for (const id of ["automations-switch", "automation-toggle", "automations-new", "automation-edit"]) expect(screen.queryByTestId(id)).toBeNull();
  expect(screen.getByTestId("automation-view")).toBeInTheDocument(); // a member may open it read only
  expect(screen.queryByRole("button", { name: /More for/ })).toBeNull();
  cleanup();

  session.isAdmin = true;
  open();
  expect(screen.getByTestId("automations-new")).toHaveAttribute("href", "/p/acme-press/automations/new"); // the builder (S3)
  await userEvent.click(screen.getByLabelText("Automations of this project: On"));
  expect(putSettings.mock.calls[0][0]).toEqual({ enabled: false, version: 5 });
  await userEvent.click(screen.getByTestId("automation-toggle").querySelector("input") ?? screen.getByTestId("automation-toggle"));
  expect(putOne.mock.calls[0][0]).toMatchObject({ id: "au_000000000001", body: { state: "off", version: 3, name: "Brand voice before Review" } });
});

it("a proposal is a card with the lead, the reason and 'would change'; only an admin gets Open in builder and Decline, each with the version read", async () => {
  session.isAdmin = false;
  open();
  expect(screen.getByText("Proposed by Reach Lead")).toBeInTheDocument();
  expect(screen.getByTestId("proposal-reason")).toHaveTextContent("Why: The tone slipped.");
  expect(screen.getByTestId("proposal-change")).toHaveTextContent("Would change Brand voice before Review");
  expect(screen.queryByTestId("proposal-open")).toBeNull();
  expect(screen.queryByTestId("proposal-decline")).toBeNull();
  cleanup();

  session.isAdmin = true;
  open();
  await userEvent.click(screen.getByTestId("proposal-open"));
  expect(openProposal.mock.calls[0][0]).toEqual({ id: "au_000000000009", version: 1 });
  await userEvent.click(screen.getByTestId("proposal-decline"));
  expect(declineProposal.mock.calls[0][0]).toEqual({ id: "au_000000000009", version: 1 });
});

it("an automation that is off because its agent was removed says so, and asks who does it before it goes on", async () => {
  session.isAdmin = true;
  putOne.mockClear();
  Object.assign(automation, { state: "off", agentRemoved: { name: "web-lead", again: true } });
  open();
  expect(screen.getByTestId("automation-agent-removed")).toHaveTextContent("web-lead was removed. Choose who takes this over and switch the automation on.");
  const toggle = () => screen.getByTestId("automation-toggle").querySelector("input") ?? screen.getByTestId("automation-toggle");
  await userEvent.click(toggle());
  expect(putOne).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Keep it off" }));
  expect(putOne).not.toHaveBeenCalled();
  await userEvent.click(toggle());
  await userEvent.click(screen.getByTestId("automation-switch-on"));
  expect(putOne.mock.calls[0][0]).toMatchObject({ body: { state: "on", version: 3 } });
  cleanup();

  Object.assign(automation, { agentRemoved: { name: "web-lead", again: false } });
  open();
  await userEvent.click(toggle()); // nobody has the name: it only goes on with another agent
  expect(screen.getByRole("group", { name: "web-lead was removed. Who does this now?" })).toBeInTheDocument();
  expect(screen.getByTestId("automation-switch-on-choose")).toHaveAttribute("href", "/p/acme-press/automations/au_000000000001/edit");
  expect(screen.queryByTestId("automation-switch-on")).toBeNull();
  expect(putOne).toHaveBeenCalledTimes(1);
  Object.assign(automation, { state: "on", agentRemoved: null });
});

it("an automation with a filter that cannot be read says that it does not run, and shows no filter of its own making", () => {
  session.isAdmin = true;
  const { filters, actions } = automation;
  Object.assign(automation, { filters: { priority: "high", by: 5, later: true }, unreadableFilters: ["by", "later"], unreadableActions: [1], actions: [...actions, { type: "unreadable" }] });
  open();
  expect(screen.getByText("A filter of this automation cannot be read, so it does not run. Choose its filters again and save it. The actions of this automation cannot be read, so it does not run. Choose its actions again and save it.")).toBeInTheDocument();
  expect(screen.getByText(/moves from In progress to Review.*priority is [Hh]igh.*ask the project's lead/)).toBeInTheDocument();
  Object.assign(automation, { filters, unreadableFilters: [], actions, unreadableActions: [] });
});
