import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { BoundaryListResponse } from "../../api/types";
import { BoundaryOnDialog } from "./BoundaryOnDialog";

const row = { agentId: "helper", agentName: "Helper", projectSlug: "one", projectName: "One", comments: 14, tickets: 1, otherChanges: 0, asLead: 3, last: "2026-12-20T10:00:00.000Z" };
const shown: BoundaryListResponse = { since: "2026-10-24T10:00:00.000Z", until: "2026-12-23T10:00:00.000Z", days: 60, mark: "a".repeat(64), rows: [row], apart: [{ ...row, agentId: "asleep", agentName: "Asleep", why: "agent_off" }], refused: null };
type On<T> = { onSuccess: (value: T) => void; onError: (error: unknown) => void };
const read = vi.fn<(body: undefined, on: On<BoundaryListResponse>) => void>();
const write = vi.fn<(write: unknown, on: On<undefined>) => void>();
vi.mock("../../api/boundaryList", () => ({ useBoundaryList: () => ({ mutate: read, isPending: false }) }));
vi.mock("../../api/agents", () => ({ useAgentWrite: () => ({ mutate: write, isPending: false }), addAgentToProjectWrite: (id: string, slug: string) => `${id} in ${slug}` }));
// The day these lists were read: a date of another year is shown with its year. Only the date stands still, timers go on.
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-23T10:00:00.000Z") }); });
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.useRealTimers(); });
const button = (name: string) => screen.getByRole("button", { name, hidden: true });

it("stays open after Make member, and On goes with the newest list", () => {
  const later = { ...shown, mark: "b".repeat(64), rows: [] };
  read.mockImplementationOnce((_, on) => on.onSuccess(shown)).mockImplementationOnce((_, on) => on.onSuccess(later)).mockImplementationOnce((_, on) => on.onSuccess(shown));
  write.mockImplementationOnce((_, on) => on.onSuccess(undefined));
  const turnOn = vi.fn();
  render(<BoundaryOnDialog busy={false} turnOn={turnOn} onClose={vi.fn()} />);
  expect(screen.getByTestId("boundary-list")).toHaveTextContent("helper (Helper) in One");
  expect(screen.getByTestId("boundary-list")).toHaveTextContent("14 comments, 1 new ticket. Last on 20 Dec. 3 of these while it was the lead there.");
  expect(screen.getByTestId("boundary-list-apart")).toHaveTextContent("as soon as they come back");
  expect(screen.getByTestId("boundary-list-apart")).toHaveTextContent("asleep (Asleep) in One");
  fireEvent.click(button("Make helper (Helper) a member of One"));
  expect(write.mock.calls[0]![0]).toBe("helper in one");
  expect(screen.getByTestId("boundary-list")).toHaveTextContent("The list is empty.");
  fireEvent.click(button("Turn it on"));
  expect(turnOn.mock.calls[0]![0]).toEqual({ since: later.since, mark: later.mark });
  turnOn.mock.calls[0]![1](new ApiError(409, "stale", "The list of agents changed: look at it again"));
  expect(read).toHaveBeenCalledTimes(3);
});

it("shows what was refused while it is on, and does not ask to turn it on", () => {
  const line = { agentId: "helper", agentName: "Helper", projectSlug: "two", projectName: "Two", refusals: 3, last: "2026-12-21T10:00:00.000Z", canJoin: true };
  const refused = { since: "2026-12-19T10:00:00.000Z", rows: [line, { ...line, agentName: "Asleep", agentId: "asleep", refusals: 1, canJoin: false }], more: 7, complete: false };
  read.mockImplementationOnce((_, on) => on.onSuccess({ ...shown, refused })).mockImplementationOnce((_, on) => on.onSuccess({ ...shown, refused: { ...refused, rows: [], more: 0, complete: true } }));
  write.mockImplementationOnce((_, on) => on.onSuccess(undefined));
  render(<BoundaryOnDialog busy={false} onClose={vi.fn()} />);
  const part = screen.getByTestId("boundary-refused");
  for (const text of ["Refused since 19 Dec", "helper (Helper) in Two", "A refusal is not a request: make an agent a member only if it should work in that project.", "3 writes refused. Last on 21 Dec.", "1 write refused, on 21 Dec.", "7 more refusals", "can be incomplete"]) expect(part).toHaveTextContent(text);
  expect(screen.queryByRole("button", { name: "Turn it on", hidden: true })).toBeNull();
  expect(screen.queryByRole("button", { name: "Make asleep (Asleep) a member of Two", hidden: true })).toBeNull();
  fireEvent.click(button("Make helper (Helper) a member of Two"));
  expect(write.mock.calls[0]![0]).toBe("helper in two");
  expect(screen.getByTestId("boundary-refused")).toHaveTextContent("Nothing was refused.");
  expect(button("Make helper (Helper) a member of One")).toHaveFocus();
});

it("cannot turn it on when the list cannot be read", () => {
  read.mockImplementationOnce((_, on) => on.onError(new ApiError(409, "conflict", "The list of agents cannot be read now")));
  render(<BoundaryOnDialog busy={false} turnOn={vi.fn()} onClose={vi.fn()} />);
  expect(screen.getByRole("alert", { hidden: true })).toHaveTextContent("cannot be read now");
  expect(button("Turn it on")).toBeDisabled();
});

it("keeps the keyboard on the line that takes the place of the one that went", () => {
  const all = ["One", "Two", "Three"].map((name) => ({ ...row, projectSlug: name.toLowerCase(), projectName: name }));
  const left = (...names: string[]) => ({ ...shown, rows: all.filter((r) => names.includes(r.projectName)) });
  for (const list of [left("One", "Two", "Three"), left("One", "Three"), left("One"), left()]) read.mockImplementationOnce((_, on) => on.onSuccess(list));
  write.mockImplementation((_, on) => on.onSuccess(undefined));
  render(<BoundaryOnDialog busy={false} turnOn={vi.fn()} onClose={vi.fn()} />);
  expect(screen.getByTestId("boundary-list")).toHaveTextContent("3 combinations of an agent and a project.");
  fireEvent.click(button("Make helper (Helper) a member of Two"));
  expect(button("Make helper (Helper) a member of Three")).toHaveFocus();
  fireEvent.click(button("Make helper (Helper) a member of Three")); // the last one went: the one above it
  expect(button("Make helper (Helper) a member of One")).toHaveFocus();
  fireEvent.click(button("Make helper (Helper) a member of One"));
  expect(button("Turn it on")).toHaveFocus();
});

it("promises nothing about the setting while the project roles are on", () => {
  const refused = { since: "2026-12-19T10:00:00.000Z", rows: [], more: 0, complete: true };
  read.mockImplementation((_, on) => on.onSuccess({ ...shown, refused }));
  render(<BoundaryOnDialog busy={false} held="roles" turnOn={vi.fn()} onClose={vi.fn()} />);
  const dialog = screen.getByTestId("boundary-on-dialog");
  for (const text of ["This only saves the setting and changes nothing now. Because the project roles are on,", "It counts from the moment that the project roles or this setting turned it on", "this holds also when the owner's account is switched off"]) expect(dialog).toHaveTextContent(text);
  for (const text of ["From now on an agent", "this setting works as Log"]) expect(dialog).not.toHaveTextContent(text);
});

it("does not say that nothing was refused while a refusal is not written down", () => {
  const refused = { since: "2026-12-19T10:00:00.000Z", rows: [], more: 0, complete: true };
  read.mockImplementation((_, on) => on.onSuccess({ ...shown, refused }));
  render(<BoundaryOnDialog busy={false} held="unreadable" onClose={vi.fn()} />);
  expect(screen.getByTestId("boundary-refused")).toHaveTextContent("What is refused now is not written down.");
  const dialog = screen.getByTestId("boundary-on-dialog");
  for (const text of ["Nothing was refused.", "this setting works as Log"]) expect(dialog).not.toHaveTextContent(text);
});
