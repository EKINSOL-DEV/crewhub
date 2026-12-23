import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { FirstVersionPreviewResponse, FirstVersionRequest } from "../../api/types";
import { FirstVersionDialog } from "./FirstVersionDialog";

const plan: FirstVersionPreviewResponse = {
  projectId: "pr_1", slug: "old-one", name: "Old one", archived: false, createdAt: "2026-12-20T10:00:00.000Z",
  olderVersion: "An older version made this project", state: "active", inForce: true,
  accounts: [{ id: "pat", displayName: "Pat", disabled: false, kinds: ["member"], roles: ["contributor", "planner"] }],
  leftOut: [{ id: "sam", displayName: "Sam", disabled: false, reason: "was_restricted", roles: ["contributor"], cannot: [{ id: "ticket.create", name: "Make a ticket", summary: "Create a ticket (all of it)", more: true, after: "deny" }, { id: "ticket.close", name: "Close a ticket", summary: "Move to Done", more: false, after: "conditional" }], giveBack: "An admin can give it by hand" }],
  restricted: [], hash: "a".repeat(64),
};
const preview = vi.fn<(body: undefined, callbacks: { onSuccess: (plan: FirstVersionPreviewResponse) => void }) => void>();
const give = vi.fn<(body: FirstVersionRequest, callbacks: { onSuccess: () => void; onError: (error: ApiError) => void }) => void>();
vi.mock("../../api/firstVersion", () => ({
  usePreviewFirstVersion: () => ({ mutate: preview, isPending: false }),
  useGiveFirstVersion: () => ({ mutate: give, isPending: false }),
}));
vi.mock("../Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("names why, who is left out with what and the way back, and confirms only with a reason and what was shown last", () => {
  const later = { ...plan, hash: "b".repeat(64) };
  preview.mockImplementationOnce((_, on) => on.onSuccess(plan)).mockImplementationOnce((_, on) => on.onSuccess(later));
  give.mockImplementationOnce((_, on) => on.onError(new ApiError(409, "stale", "changed"))).mockImplementationOnce((_, on) => on.onSuccess());
  const given = vi.fn();
  render(<FirstVersionDialog slug="old-one" onClose={vi.fn()} onGiven={given} />);
  expect(screen.getByTestId("first-version-dialog")).toHaveTextContent("An older version made this project");
  expect(screen.getByTestId("first-version-dialog")).toHaveTextContent(/The project was made 20 Dec( 2026)? at \d\d:\d\d\./);
  const out = screen.getByTestId("first-version-left-out");
  for (const text of ["Sam was restricted before", "Make a ticket", "Create a ticket (all of it)", "Once the roles are on, Sam may not, or only in some situations:", "Close a ticket (depends on the situation)", "An admin can give it by hand"]) expect(out).toHaveTextContent(text);
  expect(out).not.toHaveTextContent("Move to Done"); /* says no more than the name */
  const go = screen.getByRole("button", { name: "Give the first version", hidden: true });
  expect(go).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "  went back a version " } });
  fireEvent.click(go);
  expect(give.mock.calls[0]![0]).toEqual({ reason: "went back a version", hash: plan.hash });
  expect(given).not.toHaveBeenCalled();
  expect(screen.getByRole("alert", { hidden: true })).toHaveTextContent("Something changed since you looked");
  fireEvent.click(go);
  expect(give.mock.calls[1]![0].hash).toBe(later.hash);
  expect(given).toHaveBeenCalledOnce();
});

it("says of an archived project that it is, inside the sentence", () => {
  preview.mockImplementationOnce((_, on) => on.onSuccess({ ...plan, archived: true }));
  render(<FirstVersionDialog slug="old-one" onClose={vi.fn()} onGiven={vi.fn()} />);
  expect(screen.getByTestId("first-version-dialog")).toHaveTextContent(/at \d\d:\d\d and is archived\./);
});

it("says only may not when no right in the list depends on the situation", () => {
  const [sam] = plan.leftOut;
  preview.mockImplementationOnce((_, on) => on.onSuccess({ ...plan, leftOut: [{ ...sam, cannot: sam.cannot.filter((x) => x.after === "deny") }] }));
  render(<FirstVersionDialog slug="old-one" onClose={vi.fn()} onGiven={vi.fn()} />);
  expect(screen.getByText("Once the roles are on, Sam may not:")).toBeInTheDocument();
});
