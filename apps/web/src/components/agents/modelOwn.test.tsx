/* CL-968: who has no model or no thinking level of its own hears that, and only what a person chose is saved: never the first of the list. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import shipped from "../../../../../config/models.json";
import { api } from "../../api/client";
import type { AgentDetailOut, AgentProfileOut, LaneOut } from "../../api/types";
import { AgentsRoles } from "./AgentsRoles";
import { LaneModel } from "./LaneModel";

vi.mock("../../state/session", () => ({ useSession: () => ({ isAdmin: true, isOwner: true }) }));

const put = vi.fn();
let models: () => Promise<unknown>;
let profile: AgentProfileOut;
const NONE = "This agent has no model of its own. Choose one first.";
const LEVEL = "Choose a thinking level first.";
const yes = () => screen.getByRole("button", { name: "Yes, set it" });
const pick = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
const texts = (label: string) => [...screen.getByLabelText<HTMLSelectElement>(label).options].map((o) => o.text);

beforeEach(() => {
  put.mockClear();
  models = () => Promise.resolve({ models: shipped.models });
  vi.spyOn(api, "get").mockImplementation(((url: string) => (url.endsWith("/api/models") ? models() : Promise.resolve({ profiles: [profile] }))) as typeof api.get);
  vi.spyOn(api, "put").mockImplementation(((_: string, body: unknown) => { put(body); return Promise.resolve({}); }) as typeof api.put);
});

async function lanePage(desired: { model?: string; effort?: string }) {
  const lane = { id: "ln_1", kind: "claude", revision: 7, desired } as unknown as LaneOut;
  await act(async () => { render(<QueryClientProvider client={new QueryClient()}><LaneModel lane={lane} agent={{ id: "docs-lead" } as unknown as AgentDetailOut} /></QueryClientProvider>); });
  await act(async () => { fireEvent.click(screen.getByTestId("model-change")); });
}
async function rolesPage(kind: "claude" | "codex" | "opencode", model: string, effort: string | null) {
  profile = { id: "pf_1", key: "builders", variant: "", label: "Builders", kind, model, effort, membersText: "", sort: 1, revision: 4, lanes: 1 } as AgentProfileOut;
  await act(async () => { render(<QueryClientProvider client={new QueryClient()}><AgentsRoles /></QueryClientProvider>); });
  await act(async () => { fireEvent.click(await screen.findByTestId("role-model-change")); });
}
const saved = async () => {
  await act(async () => { fireEvent.click(yes()); });
  await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
  return put.mock.calls[0][0] as unknown;
};

it("an agent without a model says so, and an untouched form saves nothing", async () => {
  await lanePage({});
  expect(screen.getByLabelText("Model")).toHaveDisplayValue("No model of its own");
  expect(screen.getByText(NONE)).toBeInTheDocument();
  expect(screen.queryByLabelText("Thinking level")).toBeNull();
  expect(yes()).toBeDisabled();
  fireEvent.click(yes());
  expect(put).not.toHaveBeenCalled();
});

it("then what the person chose is saved: the model and the thinking level", async () => {
  await lanePage({});
  pick("Model", "opus");
  expect(screen.getByLabelText("Thinking level")).toHaveDisplayValue("Not chosen");
  expect(screen.getByText(LEVEL)).toBeInTheDocument();
  expect(yes()).toBeDisabled();
  pick("Thinking level", "high");
  expect(texts("Thinking level")).not.toContain("Not chosen");
  expect(screen.getByText("Set the model of docs-lead to: opus (high)?")).toBeInTheDocument();
  expect(await saved()).toEqual({ model: "opus", effort: "high", revision: 7 });
});

it("a person can go back to no model, and can type one", async () => {
  await lanePage({});
  pick("Model", "opus");
  pick("Model", "");
  expect(screen.getByText(NONE)).toBeInTheDocument();
  pick("Model", "_other");
  pick("Model id", "my-model");
  pick("Thinking level", "low");
  expect(await saved()).toEqual({ model: "my-model", effort: "low", revision: 7 });
});

it("the same while the list of models is not there", async () => {
  models = () => new Promise(() => undefined);
  await lanePage({});
  expect(screen.getByText(NONE)).toBeInTheDocument();
  pick("Model", "_other");
  pick("Model id", "my-model");
  expect(yes()).toBeDisabled();
  pick("Thinking level", "low");
  expect(await saved()).toEqual({ model: "my-model", effort: "low", revision: 7 });
});

it("an agent with a model and no thinking level is not given one", async () => {
  await lanePage({ model: "opus" });
  await screen.findByRole("option", { name: "Not chosen" });
  expect(screen.getByLabelText("Model")).toHaveValue("opus");
  expect(yes()).toBeDisabled();
});

it("an agent with both is saved as it was, and has no choice for none", async () => {
  await lanePage({ model: "opus", effort: "high" });
  expect(texts("Model")).not.toContain("No model of its own");
  expect(texts("Thinking level")).not.toContain("Not chosen");
  expect(await saved()).toEqual({ model: "opus", effort: "high", revision: 7 });
});

it.each([["claude", "opus"], ["codex", "gpt-6.1-sol"]] as const)("a role of %s without a thinking level is not given one", async (kind, model) => {
  await rolesPage(kind, model, null);
  await screen.findByRole("option", { name: "Not chosen" });
  expect(yes()).toBeDisabled();
  pick("Thinking level", "high");
  expect(await saved()).toEqual({ model, effort: "high", revision: 4 });
});

it("a role of opencode takes no thinking level, so nothing is asked", async () => {
  await rolesPage("opencode", "some/model", null);
  expect(screen.queryByText(LEVEL)).toBeNull();
  expect(await saved()).toEqual({ model: "some/model", effort: null, revision: 4 });
});

it("another model that does not take the thinking level of the agent: the person chooses again", async () => {
  models = () => Promise.resolve({ models: [{ kind: "claude", model: "one", label: "One", efforts: ["high"] }, { kind: "claude", model: "two", label: "Two", efforts: ["low", "medium"] }] });
  await lanePage({ model: "one", effort: "high" });
  await screen.findByRole("option", { name: "Two" });
  pick("Model", "two");
  expect(screen.getByText(LEVEL)).toBeInTheDocument();
  expect(yes()).toBeDisabled();
  pick("Thinking level", "low");
  expect(await saved()).toEqual({ model: "two", effort: "low", revision: 7 });
});
