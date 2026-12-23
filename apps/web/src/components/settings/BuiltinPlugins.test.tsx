/* CL-859: a removal needs a reason and sends the revision that was seen; a removed plugin says who, when and why, and can be restored. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";

const send = vi.fn();
const base = { reason: "", removedBy: "", removedAt: "", removable: true, pending: null };
const builtins = [
  { ...base, id: "release-report", state: "ok", revision: 2 },
  { ...base, id: "watchdog-nudge", state: "removed", revision: 1, reason: "too loud", removedBy: "u1", removedAt: "2026-12-01T10:00:00Z", pending: "removal" },
  { ...base, id: "automations", state: "ok", revision: 0, removable: false },
];
vi.mock("../../api/plugins", () => ({ usePlugins: () => ({ data: { builtins } }), useSetBuiltinRemoved: () => ({ mutate: send, reset: () => undefined, isPending: false, error: null }) }));
vi.mock("../../api/principals", () => ({ usePrincipals: () => ({ data: { principals: [{ id: "u1", displayName: "Ada" }] } }) }));

import { BuiltinPlugins } from "./BuiltinPlugins";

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
  expect(report.getByText(/seven days after its release, and crewhub cannot write it later/)).toBeInTheDocument();
  fireEvent.change(report.getByLabelText("Why"), { target: { value: " not used " } });
  fireEvent.click(confirm());
  expect(send.mock.calls[1]?.[0]).toEqual({ id: "release-report", removed: true, reason: "not used", revision: 2 });
});
