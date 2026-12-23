/* CL-312 S3: a member sees no Save; Save sends the version and a 409 shows the reload. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";

const session = { isAdmin: false };
const putOne = vi.fn();
const automation = {
  id: "au_000000000001", projectSlug: "acme-press", name: "Brand voice", position: 2, state: "on", moment: "review", stopAfter: false, version: 3,
  when: { type: "moved", from: "in_progress", to: "review" }, filters: {}, actions: [{ type: "ask", agent: "@lead", instruction: "Check it." }],
  createdBy: "owner", createdAt: "t", updatedBy: "owner", updatedAt: "t", deletedAt: null,
};
const opened = { ...automation, id: "au_000000000002", name: "Brand voice and tone", state: "draft", version: 2, proposedBy: "reach-lead", reason: "The tone slipped.", changeOf: "au_000000000001" };
const schema = {
  version: 1, moments: [], statuses: ["backlog", "planned", "in_progress", "review", "done"], kinds: ["task", "bug"], priorities: ["high", "low"], whenTypes: [{ id: "created", moment: "created" }, { id: "moved", moment: null }],
  movedTo: ["planned", "review"], actionTypes: [{ id: "ask", fields: [] }, { id: "send_to", fields: [] }, { id: "add_label", fields: [] }],
  limits: { nameMax: 60, labelMax: 40, instructionMax: 280, actionsMax: 5, sendToMax: 1, automationsPerProject: 50 }, agentTokens: ["@lead"], neverDo: ["set a ticket to Done"],
};
vi.mock("../../state/session", () => ({ useSession: () => session }));
vi.mock("../../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../../components/board/queries", () => ({ useAuthed: () => true, useProjectsAuthed: () => ({ isSuccess: true, data: { projects: [{ slug: "acme-press", name: "Acme Press" }] } }) }));
vi.mock("@plugins/automations/web/builder/askAssistant", () => ({ useAskAssistant: () => null }));
vi.mock("@plugins/automations/web/api", async (original) => ({
  ...(await original<typeof import("@plugins/automations/web/api")>()),
  useAutomationSchema: () => ({ data: { schema } }),
  useAutomations: () => ({ isSuccess: true, data: { automations: [automation, opened], settings: { enabled: true, version: 1 } }, refetch: vi.fn() }),
  useValidateAutomation: () => ({ mutate: (_a: unknown, o: { onSuccess: (r: unknown) => void }) => o.onSuccess({ ok: true, errors: [], automation: null }) }),
  usePreviewAutomation: () => ({ mutate: vi.fn(), isPending: false, isError: false }),
  useCreateAutomation: () => ({ mutate: vi.fn(), isPending: false }),
  usePutAutomation: () => ({ mutate: putOne, isPending: false }),
}));

import { BuiltinPage } from "../builtinPages";

afterEach(cleanup);
const open = (id = "au_000000000001") => {
  const qc = new QueryClient();
  qc.setQueryData(["agents"], { agents: [] }); // fresh: no request is made
  return render(<QueryClientProvider client={qc}><MemoryRouter initialEntries={[`/p/acme-press/automations/${id}/edit`]}><Routes><Route path="/p/:slug/automations/:id/edit" element={<BuiltinPage id="automations" page="builder" />} /></Routes></MemoryRouter></QueryClientProvider>);
};

it("a member sees the automation and no Save; Save sends the version and a 409 shows the reload", async () => {
  session.isAdmin = false;
  open();
  expect(screen.getByTestId("builder-sentence")).toHaveTextContent("ask the project's lead");
  expect(screen.queryByTestId("builder-save")).toBeNull();
  expect(screen.queryByTestId("builder-ask")).toBeNull();
  cleanup();

  session.isAdmin = true;
  putOne.mockImplementation((_a: unknown, o: { onError: (e: unknown) => void }) => o.onError(new ApiError(409, "version_conflict", "stale", { currentVersion: 4 })));
  open();
  await userEvent.type(screen.getByTestId("builder-name"), " v2");
  await new Promise((r) => setTimeout(r, 450)); // the validator's moment
  await userEvent.click(await screen.findByTestId("builder-save"));
  expect(putOne.mock.calls[0][0]).toMatchObject({ id: "au_000000000001", body: { name: "Brand voice v2", version: 3, position: 2 } });
  expect(await screen.findByTestId("builder-conflict")).toHaveTextContent("Your changes are not saved");
  expect(screen.getByRole("button", { name: "Load their version" })).toBeInTheDocument();
});

it("above the sentence stands what the automation is: on, or a draft", () => {
  session.isAdmin = true;
  open();
  expect(screen.getByText("Your automation · On")).toBeInTheDocument();
  cleanup();
  open("au_000000000002");
  expect(screen.getByText("Your automation · Draft")).toBeInTheDocument();
});

it("a draft opened from a lead's proposal says who proposed it, why, and which automation it would change", () => {
  session.isAdmin = true;
  open("au_000000000002");
  const note = screen.getByTestId("builder-proposed");
  expect(note).toHaveTextContent("Proposed by reach-lead");
  expect(note).toHaveTextContent("Why: The tone slipped.");
  expect(screen.getByTestId("builder-change")).toHaveTextContent("Would change Brand voice. The old automation stays as it is until you switch it off.");
});

it("an automation with a damaged filter opens with the filters that can be read, so none of those is lost", async () => {
  session.isAdmin = true;
  putOne.mockReset();
  Object.assign(automation, { filters: { priority: "high", label: 7 }, unreadableFilters: ["label"] });
  open();
  expect(screen.getByText(/A filter of this automation cannot be read, so it does not run/)).toBeInTheDocument();
  await userEvent.type(screen.getByTestId("builder-name"), " v2");
  await new Promise((r) => setTimeout(r, 450)); // the validator's moment
  await userEvent.click(await screen.findByTestId("builder-save"));
  expect(putOne.mock.calls[0][0]).toMatchObject({ body: { filters: { priority: "high" } } });
  Object.assign(automation, { filters: {}, unreadableFilters: [] });
});

it("a draft for a removed agent asks who does it now, also when a new agent has the name", () => {
  session.isAdmin = true;
  const { actions } = opened;
  Object.assign(opened, { actions: [{ type: "ask", agent: "web-lead", instruction: "Check it." }], agentRemoved: { name: "web-lead", again: true } });
  open("au_000000000002");
  expect(screen.getByRole("combobox", { name: "Agent" })).toHaveValue("");
  expect(screen.getByTestId("builder-agent-removed")).toHaveTextContent("web-lead was removed");
  Object.assign(opened, { actions, agentRemoved: null });
});
