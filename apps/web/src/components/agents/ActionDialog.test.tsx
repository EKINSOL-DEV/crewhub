/* CL-949: what is still there after a switch that ended the request to take it away, and where it is taken away by hand. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
const calls = vi.hoisted(() => ({ get: vi.fn(), patch: vi.fn() }));
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, ...calls } }; });
import type { AgentDetailOut } from "../../api/types";
import { AgentDialogs, type OpenDialog } from "./ActionDialog";

afterEach(() => { cleanup(); vi.clearAllMocks(); });
const agent = { id: "asker", displayName: "Asker", disabled: false, revision: 3, rights: [], projects: { lead: [], member: [] } } as unknown as AgentDetailOut;
const open = (kind: OpenDialog["kind"]) => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  calls.get.mockResolvedValue({ projects: [] });
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><AgentDialogs dialog={{ kind }} agent={agent} onClose={() => {}} /></QueryClientProvider></MemoryRouter>);
};

it.each([["right", false, /helper .*alpha.*under Rights/], ["membership", false, /helper .*alpha.*under Projects/], ["membership", true, /alpha, which is archived\. Open that project again first/]])("switching off says which %s is still there (archived: %s), and where to end it", async (kind, archived, words) => {
  calls.patch.mockResolvedValue({ stillThere: [{ kind, agent: "helper", project: "alpha", archived }] });
  open("disable");
  fireEvent.click(screen.getByText("Confirm"));
  const said = await screen.findByRole("alert");
  expect(said).toHaveTextContent("It is still there");
  expect(said).toHaveTextContent(words);
  expect(screen.getByText("Open the page of helper").getAttribute("href")).toBe("/settings/agents/helper");
});

it("nothing is said when nothing is left", async () => {
  calls.patch.mockResolvedValue({ stillThere: [] });
  open("disable");
  fireEvent.click(screen.getByText("Confirm"));
  await screen.findByText("Updated.");
  expect(screen.queryByRole("alert")).toBeNull();
});

it.each([[false, "Switch off", "Switch off Asker?"], [true, "Switch on", "Switch on Asker?"]])("asks what really happens (off now: %s)", (disabled, title, question) => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><AgentDialogs dialog={{ kind: "disable" }} agent={{ ...agent, disabled }} onClose={() => {}} /></QueryClientProvider></MemoryRouter>);
  expect(screen.getByRole("heading", { name: title })).toBeInTheDocument();
  expect(screen.getByText(question)).toBeInTheDocument();
});
