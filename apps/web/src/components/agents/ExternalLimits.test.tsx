/* CL-314: the card of an external bot sends the whole list and the number with the revision it shows, and gives an admin who is not the owner only
   what takes away. */
import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { AgentDetailOut } from "../../api/types";
import { ExternalLimits } from "./ExternalLimits";

const state = vi.hoisted(() => ({ isOwner: true }));
const write = vi.hoisted(() => vi.fn());
vi.mock("../../state/session", () => ({ useSession: () => state }));
vi.mock("../../api/agents", () => ({ useAgentWrite: () => ({ mutate: vi.fn() }), setExternalLimitsWrite: write }));

const lead = (id: string, displayName: string) => ({ id, displayName, role: "lead", disabled: false }) as AgentDetailOut;
const bot = { ...lead("some-bot", "Some bot"), revision: 7, externalLimits: { perHour: 20, wakes: ["web-lead"] } } as AgentDetailOut;
const page = (agent = bot) => <ExternalLimits agent={agent} agents={[agent, lead("web-lead", "Web lead"), lead("api-lead", "Api lead")]} />;
beforeEach(() => { write.mockClear(); state.isOwner = true; });

it("the owner adds an agent, takes one off and changes the number", () => {
  const view = render(page());
  fireEvent.click(screen.getByRole("button", { name: "Add an agent" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Api lead" }));
  expect(write).toHaveBeenLastCalledWith("some-bot", { perHour: 20, wakes: ["web-lead", "api-lead"], revision: 7 });
  fireEvent.click(screen.getByRole("button", { name: "Take Web lead off the list" }));
  expect(write).toHaveBeenLastCalledWith("some-bot", { perHour: 20, wakes: [], revision: 7 });
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "121" } });
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "60" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(write).toHaveBeenLastCalledWith("some-bot", { perHour: 60, wakes: ["web-lead"], revision: 7 });
  view.rerender(page({ ...bot, externalLimits: { perHour: 20, wakes: [] } }));
  expect(screen.getByText("Nobody yet")).toBeInTheDocument();
});

it("says so when nobody is left to add", () => {
  render(page({ ...bot, externalLimits: { perHour: 20, wakes: ["web-lead", "api-lead"] } }));
  expect(screen.getByText("There is no other agent to add.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Add an agent" })).toBeNull();
});

it("another admin only takes away", () => {
  state.isOwner = false;
  render(page());
  expect(screen.queryByRole("button", { name: "Add an agent" })).toBeNull();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "21" } });
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "5" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(write).toHaveBeenLastCalledWith("some-bot", { perHour: 5, wakes: ["web-lead"], revision: 7 });
});
