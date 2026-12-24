/* CL-968: the list of models has a new first entry for Codex (gpt-6.3-astra). Only a form where nothing is chosen yet starts with it: whoever has a model keeps it, also when a form is
   opened and saved without touching the model. Against the list we ship. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import shipped from "../../../../../config/models.json";
import { api } from "../../api/client";
import type { AgentDetailOut, AgentProfileOut, LaneOut, ModelOut } from "../../api/types";
import { useModelChoice } from "../settings/projects/useModelChoice";
import { AgentsRoles } from "./AgentsRoles";
import { LaneModel } from "./LaneModel";

vi.mock("../../state/session", () => ({ useSession: () => ({ isAdmin: true, isOwner: true }) }));

const LIST = shipped.models as ModelOut[];
const role = (model: string, effort: string): AgentProfileOut => ({ id: "pf_1", key: "builders", variant: "", label: "Builders", kind: "codex", model, effort, membersText: "", sort: 1, revision: 4, lanes: 1 });
const put = vi.fn();
let models: () => Promise<unknown>;

async function rolesPage(p: AgentProfileOut) {
  vi.spyOn(api, "get").mockImplementation(((url: string) => (url.endsWith("/api/models") ? models() : Promise.resolve({ profiles: [p] }))) as typeof api.get);
  vi.spyOn(api, "put").mockImplementation(((_: string, body: unknown) => { put(body); return Promise.resolve({}); }) as typeof api.put);
  await act(async () => { render(<QueryClientProvider client={new QueryClient()}><AgentsRoles /></QueryClientProvider>); });
  await act(async () => { fireEvent.click(await screen.findByTestId("role-model-change")); });
}
const listIn = () => screen.findByRole("option", { name: "GPT-6.3-Astra" });
const save = async () => {
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Yes, set it" })); });
  await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
  return put.mock.calls[0][0] as unknown;
};
beforeEach(() => { put.mockClear(); models = () => Promise.resolve({ models: LIST }); });

it("a form where nothing is chosen yet starts with the first of the list", () => {
  const { result } = renderHook(() => useModelChoice({ models: LIST, programs: ["codex"], noEffort: "medium" }));
  expect(result.current.modelId).toBe("gpt-6.3-astra");
});

it("a role on gpt-6.1-sol, opened and saved without touching anything, stays as it is", async () => {
  await rolesPage(role("gpt-6.1-sol", "high"));
  await listIn();
  expect(screen.getByLabelText("Model")).toHaveValue("gpt-6.1-sol");
  expect(await save()).toEqual({ model: "gpt-6.1-sol", effort: "high", revision: 4 });
});

it("the same while the list is still loading, and when it cannot be read", async () => {
  models = () => new Promise(() => undefined);
  await rolesPage(role("gpt-6.1-sol", "high"));
  expect(await save()).toEqual({ model: "gpt-6.1-sol", effort: "high", revision: 4 });
});

it("a role on a model that left the list keeps its model", async () => {
  await rolesPage(role("gpt-5.6-sol", "high"));
  await listIn();
  expect(await save()).toEqual({ model: "gpt-5.6-sol", effort: "high", revision: 4 });
});

it("an agent on Codex has no form for its model in the app, so nothing there can change it", () => {
  const lane = { id: "ln_1", kind: "codex", desired: { model: "gpt-6.1-sol", effort: "high" } } as unknown as LaneOut;
  render(<QueryClientProvider client={new QueryClient()}><LaneModel lane={lane} agent={{ id: "docs-lead" } as unknown as AgentDetailOut} /></QueryClientProvider>);
  expect(screen.queryByRole("button")).toBeNull();
});
