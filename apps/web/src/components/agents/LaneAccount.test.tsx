/* CL-954: a change of a lane names the revision the page shows, and a lane that somebody else changed says so. */
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { AgentDetailOut, LaneOut } from "../../api/types";
import type { Inventory } from "./AgentFacts";
import { LaneAccount, LanePermission } from "./LaneAccount";
import { LaneModel } from "./LaneModel";

const state = vi.hoisted(() => ({ error: null as unknown }));
const write = vi.hoisted(() => vi.fn());
vi.mock("../../state/session", () => ({ useSession: () => ({ isOwner: true }) }));
vi.mock("../../api/agents", () => ({ useAgentWrite: () => ({ mutate: vi.fn(), error: state.error }), setLaneAccountWrite: write, setLanePermissionModeWrite: write, setLaneModelWrite: write }));
vi.mock("../../api/models", () => ({ useModels: () => [{ kind: "claude", model: "opus", label: "opus", efforts: ["high"] }], useModelsFailed: () => false }));

const lane = { id: "l", kind: "claude", revision: 7, desired: { account: 1, model: "opus", effort: "high", permissionMode: "default" } } as unknown as LaneOut;
const data = { accounts: [{ id: 1, label: "One" }, { id: 2, label: "Two" }] } as unknown as Inventory;
const page = () => <LaneAccount lane={lane} data={data} agent={{ id: "web-lead" } as AgentDetailOut} />;

it("names the revision, and says when the lane was changed meanwhile", () => {
  const view = render(page());
  fireEvent.click(screen.getByRole("button", { name: "Change account" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Two" }));
  expect(write).toHaveBeenCalledWith("web-lead", { accountId: 2, revision: 7 });
  state.error = new ApiError(409, "request_stale", "x");
  view.rerender(page());
  expect(screen.getByRole("alert")).toHaveTextContent("The lane was changed meanwhile: the page shows it again. Check it and try again.");
});

it("a form names the lane as it was when the form was opened, also when the page has read a newer one since", () => {
  const agent = { id: "web-lead" } as AgentDetailOut, both = (l: LaneOut) => <><LaneModel lane={l} agent={agent} /><LanePermission lane={l} agent={agent} /></>;
  state.error = null;
  const view = render(both(lane));
  fireEvent.click(screen.getByTestId("model-change"));
  fireEvent.click(screen.getByRole("button", { name: "Change permission mode" }));
  fireEvent.click(screen.getByRole("menuitem"));
  view.rerender(both({ ...lane, revision: 8 }));
  for (const yes of screen.getAllByRole("button", { name: /^Yes/ })) { write.mockClear(); fireEvent.click(yes); expect(write).toHaveBeenCalledWith("web-lead", expect.objectContaining({ revision: 7 })); }
});
