import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { PermissionReport } from "../../api/permissionPreview";
import type { FillingObstacle, FirstFillingRequest, FirstFillingResponse, PermissionPreviewItem } from "../../api/types";
import { FirstFilling } from "./FirstFilling";

const fill = vi.fn<(body: FirstFillingRequest, on: { onSuccess: (done: FirstFillingResponse) => void; onError: (error: Error) => void }) => void>();
vi.mock("../../api/firstFilling", () => ({ useFillRoles: () => ({ mutate: fill, isPending: false }) }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const none = { gains: 0, losses: 0, conditional: 0, retained: 0, remainingLosses: 0 };
const group = { actions: none, transitions: none };
const item = (project: string, principalId: string, more: Partial<PermissionPreviewItem> = {}): PermissionPreviewItem => ({
  project, archived: false, principalId, enabled: true, roles: ["contributor", "planner"], changes: [], plannedChanges: [], newChanges: [], ...more,
});
const report = (fillingObstacles: FillingObstacle[], items = [item("design", "mira"), item("design", "web-lead", { roles: ["lead_agent"], enabled: false }), item("old", "mira", { archived: true })]) => ({
  state: "unseeded", basis: "mapping", retainAgentWork: false, agentWriteBoundary: "on", agentWriteBoundaryRevision: 1, version: "a".repeat(64), total: items.length, verified: false,
  catalogueCeilingsOnly: true, newActions: [], withoutFirstVersion: [], fillingObstacles, items, existing: group, planned: group, fresh: group,
}) satisfies PermissionReport;
const way = (kind: FillingObstacle["kind"], more: Partial<FillingObstacle> = {}): FillingObstacle => ({ kind, unreadable: false, projects: [], changed: 0, disabled: 0, archived: 0, sentences: [], ...more });

function Page({ shown, onDone = vi.fn(), onChanged = vi.fn() }: { shown: PermissionReport; onDone?: (done: FirstFillingResponse) => void; onChanged?: () => void }) {
  const [reason, setReason] = useState("");
  return <FirstFilling report={shown} reason={reason} onReason={setReason} onDone={onDone} onChanged={onChanged} />;
}

it("names everything in the way and gives no button", () => {
  render(<Page shown={report([
    way("not_ready", { sentences: ["The owner has not decided yet.", "It was not tried yet."] }),
    way("intake", { projects: ["design", "shop"] }), way("switch", { unreadable: true }),
    way("rights", { projects: ["design"], changed: 3, disabled: 1, archived: 0 }),
  ])} />);
  expect(screen.getAllByRole("listitem").map((line) => line.textContent)).toEqual([
    "The owner has not decided yet.", "It was not tried yet.",
    "Intake is on in: design, shop. Switch it off there first. You can switch it on again when the roles are on.",
    "crewhub cannot read whether the project roles are on. As long as this cannot be read, nothing is filled in. Look at the log of the server.",
    "In design the rights of 3 accounts would change. Switched off: 1. The comparison below shows who and what.",
  ]);
  expect(screen.queryByRole("button")).toBeNull();
});

it("shows who gets which role in which project", () => {
  render(<Page shown={report([])} />);
  const design = within(screen.getByRole("table", { name: "design" })).getAllByRole("row").slice(1).map((row) => row.textContent);
  expect(design[0]).toBe("miraContributor, PlannerNothing");
  expect(design[1]).toContain("Lead agent");
  expect(screen.getByRole("table", { name: "old · Archived project" })).toBeInTheDocument();
  expect(screen.getAllByRole("columnheader", { name: "What changes in the rights it has now" })).toHaveLength(2);
  expect(screen.getByText("Rights that are new with the roles are not counted here. They are in the comparison below.")).toBeInTheDocument();
});

it("fills them in with the reason and the comparison that was read, and says what cannot be undone", () => {
  const done = { operationId: "op_1", copyName: "before-roles-1.db" }, onDone = vi.fn();
  fill.mockImplementationOnce((_, on) => on.onError(new ApiError(503, "unavailable", "No good copy", { reason: "no_copy" })))
    .mockImplementationOnce((_, on) => on.onError(new TypeError("network"))).mockImplementationOnce((_, on) => on.onSuccess(done));
  render(<Page shown={report([])} onDone={onDone} />);
  fireEvent.click(screen.getByRole("button", { name: "Fill in the roles…" }));
  const dialog = screen.getByTestId("first-filling-dialog");
  for (const text of ["2 projects get the first version of their roles", "This cannot be undone.", "Without a good copy nothing is filled in.", "it cannot be changed later"]) expect(dialog).toHaveTextContent(text);
  const go = screen.getByRole("button", { name: "Fill in the roles", hidden: true });
  expect(go).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "  we start " } });
  fireEvent.click(go);
  expect(fill.mock.calls[0]![0]).toEqual({ reason: "we start", version: "a".repeat(64) });
  expect(screen.getByRole("alert", { hidden: true })).toHaveTextContent("No good copy");
  fireEvent.click(go);
  expect(screen.getByRole("alert", { hidden: true })).toHaveTextContent("It is not known whether this was saved");
  fireEvent.click(go);
  expect(onDone).toHaveBeenCalledWith(done);
});

it("asks for a new look when something changed", () => {
  const onChanged = vi.fn();
  fill.mockImplementationOnce((_, on) => on.onError(new ApiError(409, "stale", "changed")));
  render(<Page shown={report([])} onChanged={onChanged} />);
  fireEvent.click(screen.getByRole("button", { name: "Fill in the roles…" }));
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "we start" } });
  fireEvent.click(screen.getByRole("button", { name: "Fill in the roles", hidden: true }));
  expect(onChanged).toHaveBeenCalledOnce();
});

it("says to turn the write boundary on first, only while it is not on and rights would change", () => {
  const first = /First turn “Agent write boundary” on, on this page, and compare again\./;
  const rights = way("rights", { projects: ["design"], changed: 110 });
  const view = render(<Page shown={{ ...report([rights]), agentWriteBoundary: "log" }} />);
  expect(screen.getByRole("listitem")).toHaveTextContent(first);
  view.unmount();
  const on = render(<Page shown={report([rights])} />);
  expect(screen.getByRole("listitem")).not.toHaveTextContent(first);
  on.unmount();
  render(<Page shown={{ ...report([way("intake", { projects: ["design"] })]), agentWriteBoundary: "log" }} />);
  expect(screen.getByRole("listitem")).not.toHaveTextContent(first);
});
