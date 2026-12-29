/* CL-949: what is still there after a switch that ended the request to take it away, and where it is taken away by hand. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
const calls = vi.hoisted(() => ({ get: vi.fn(), patch: vi.fn(), del: vi.fn() }));
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, ...calls } }; });
import { ApiError } from "../../api/client";
import type { AgentDetailOut } from "../../api/types";
import { AgentDialogs, type OpenDialog } from "./ActionDialog";

afterEach(() => { cleanup(); vi.clearAllMocks(); });
const agent = { id: "asker", displayName: "Asker", disabled: false, revision: 3, rights: [], projects: { lead: [], member: [] } } as unknown as AgentDetailOut;
const open = (kind: OpenDialog["kind"], who = agent) => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  calls.get.mockResolvedValue({ projects: [] });
  render(<MemoryRouter><QueryClientProvider client={new QueryClient()}><AgentDialogs dialog={{ kind }} agent={who} onClose={() => {}} /></QueryClientProvider></MemoryRouter>);
};

it.each([["right", false, /helper .*alpha.*under Rights/], ["membership", false, /helper .*alpha.*under Projects/], ["membership", true, /alpha, which is archived\. It counts again as soon as that project is opened\. You can end it on the page of helper/]])("switching off says which %s is still there (archived: %s), and where to end it", async (kind, archived, words) => {
  calls.patch.mockResolvedValue({ stillThere: [{ kind, agent: "helper", project: "alpha", archived }] });
  open("disable");
  fireEvent.click(screen.getByText("Confirm"));
  const said = await screen.findByRole("alert");
  expect(said).toHaveTextContent("It is still there");
  expect(said).toHaveTextContent(words);
  expect(screen.getByText("Open the page of helper").getAttribute("href")).toBe("/settings/agents/helper");
});

it("a membership of an archived project is shown and can be ended, not given back", async () => {
  calls.del.mockResolvedValue({});
  open("projects", { ...agent, projects: { lead: [], member: [], memberArchived: [{ slug: "old", key: "OLD" }] } } as unknown as AgentDetailOut);
  const box = screen.getByRole("checkbox", { name: /OLD/ });
  expect(screen.getByText(/counts again as soon as the project is opened/)).toBeTruthy();
  fireEvent.click(box);
  await waitFor(() => expect(box).toHaveProperty("checked", false));
  expect(calls.del).toHaveBeenCalledWith("/api/agents/asker/projects/old");
  expect(box).toHaveProperty("disabled", true);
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

it.each([["disk_full", "access_stays", "The server's own sentence: the access has not ended."], ["fault_nothing_saved", "access_stays", "The server's own sentence: the access has not ended."], ["disk_full", null, "Could not save."]] as const)("a brake that failed: %s, %s", async (code, reason, words) => {
  calls.patch.mockRejectedValue(new ApiError(507, code, "The server's own sentence: the access has not ended.", reason ? { reason } : null));
  open("disable");
  fireEvent.click(screen.getByText("Confirm"));
  expect(await screen.findByRole("alert")).toHaveTextContent(words);
});
