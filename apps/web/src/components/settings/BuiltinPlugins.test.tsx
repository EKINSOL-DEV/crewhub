/* CL-859: a removal needs a reason and sends the revision that was seen; a removed plugin says who, when and why, and can be restored. */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

const send = vi.fn();
const base = { reason: "", removedBy: "", removedAt: "", removable: true, pending: null };
const builtins = [
  { ...base, id: "release-report", state: "ok", revision: 2 },
  { ...base, id: "watchdog-nudge", state: "removed", revision: 1, reason: "too loud", removedBy: "u1", removedAt: "2026-12-01T10:00:00Z", pending: "removal" },
  { ...base, id: "automations", state: "ok", revision: 0, removable: false },
];
let handOver: { since: string | null; notReady: string[]; paused: string[] } | null = null;
const decides = [{ id: "deploy", by: "server" }, { id: "automations", by: "paused" }, { id: "releases", by: "too_late" }];
const again = vi.fn();
vi.mock("../../api/plugins", () => ({ usePlugins: () => ({ data: { builtins, handOver, decides } }), useSetBuiltinRemoved: () => ({ mutate: send, reset: () => undefined, isPending: false, error: null }), useTryBuiltinAgain: () => ({ mutate: again, isPending: false }) }));
vi.mock("../../api/principals", () => ({ usePrincipals: () => ({ data: { principals: [{ id: "u1", displayName: "Ada" }] } }) }));

import { ApiError } from "../../api/client";
import { ToastProvider } from "../Toast";
import { BuiltinPlugins, HandOver, WhoDecides } from "./BuiltinPlugins";

it("says in red what waits, also for one that cannot be removed", () => {
  const rows = [builtins[0]!, builtins[2]!];
  rows.forEach((b) => Object.assign(b, { state: "unavailable", waits: true }));
  const { unmount } = render(<BuiltinPlugins />);
  const automations = within(screen.getByTestId("builtin-automations"));
  expect(automations.getByRole("alert")).toHaveTextContent("No automation rule runs");
  expect(automations.getByRole("alert")).toHaveAttribute("data-state", "attention");
  expect(automations.queryByRole("button")).toBeNull();
  expect(within(screen.getByTestId("builtin-release-report")).getByRole("alert")).toHaveTextContent("No release report is written");
  unmount();
  rows.forEach((b) => Object.assign(b, { state: "ok", waits: false }));
});

it("removes with a reason and restores", () => {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  render(<BuiltinPlugins />);
  expect(screen.queryByTestId("builtin-automations")).toBeNull();
  const nudge = within(screen.getByTestId("builtin-watchdog-nudge"));
  expect(nudge.getByText(/Removed by Ada on 1 Dec.*: too loud/)).toBeInTheDocument();
  fireEvent.click(nudge.getByRole("button", { name: "Restore" }));
  expect(send.mock.calls[0]?.[0]).toEqual({ id: "watchdog-nudge", removed: false, reason: "", revision: 1 });
  const report = within(screen.getByTestId("builtin-release-report"));
  fireEvent.click(report.getByRole("button", { name: "Remove" }));
  const confirm = () => report.getAllByRole("button", { name: "Remove", hidden: true }).at(-1)!;
  expect(confirm()).toBeDisabled();
  expect(report.getByText(/seven days after its release. When the plugin is back, an admin can have it written/)).toBeInTheDocument();
  fireEvent.change(report.getByLabelText("Why"), { target: { value: " not used " } });
  fireEvent.click(confirm());
  expect(send.mock.calls[1]?.[0]).toEqual({ id: "release-report", removed: true, reason: "not used", revision: 2 });
});

it("says in red that the three were not handed over, and what to do", () => {
  handOver = { since: null, notReady: ["releases"], paused: [] };
  const { rerender } = render(<HandOver />);
  expect(screen.getByRole("alert")).toHaveTextContent(/could not be asked: Releases\. crewhub decides all three itself.*back to core now/);
  handOver = { since: "2026-12-01T10:00:00Z", notReady: ["deploy", "releases"], paused: ["deploy"] };
  rerender(<HandOver />);
  expect(screen.getByRole("alert")).toHaveTextContent(/^Deploy did not start\. New work there is paused/);
  expect(screen.getByText(/without these packages: Releases\. crewhub decides those itself/)).toBeInTheDocument();
  expect(screen.queryByText(/decide all three/)).toBeNull();
  handOver = { since: "2026-12-01T10:00:00Z", notReady: [], paused: [] };
  rerender(<HandOver />);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText(/decide all three since 1 Dec/)).toBeInTheDocument();
});

it("says for each built-in feature who really decides", () => {
  render(<ToastProvider><WhoDecides /></ToastProvider>);
  expect(screen.getByText("Deploy: crewhub")).toBeInTheDocument();
  expect(screen.getByText("Automations: paused, the plugin did not start")).toBeInTheDocument();
  expect(screen.getByText("Releases: paused, the plugin answered too late three times")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /^Try again Releases: / })); // the only one: a plugin that did not start has none
  expect(again.mock.calls[0]?.[0]).toBe("releases");
  const refuse = (detail: unknown) => act(() => again.mock.calls[0]?.[1].onError(new ApiError(409, "conflict", "This plugin is not paused for late answers", detail)));
  refuse({ reason: "not_paused" });
  expect(screen.getByText("This plugin is not paused for late answers")).toBeInTheDocument();
  refuse(null); // any other conflict keeps the general words
  expect(screen.getByText("That conflicts with the current state. Reload and try again.")).toBeInTheDocument();
  expect(screen.getAllByText("This plugin is not paused for late answers")).toHaveLength(1);
});
