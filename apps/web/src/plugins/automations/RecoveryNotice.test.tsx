/* CL-860: an admin sees why the rules are paused and what was missed, and a dismissal sends the revision that was read, after a second click. */
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

const state = { recovery: { paused: false, waiting: 0, firstExpires: null as string | null, missed: [] as object[], revision: 0 } };
const mutate = vi.fn();
vi.mock("../../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("@plugins/automations/web/api", () => ({
  useAutomationRecovery: () => ({ isError: false, data: state }),
  useDismissMissed: () => ({ mutate, isPending: false }),
}));

import { RecoveryNotice } from "@plugins/automations/web/RecoveryNotice";
import { BuiltinContext } from "../builtinPage";

afterEach(cleanup);

it("says nothing without a reason, says why the rules are paused, and dismisses a missed event after a second click", async () => {
  render(<BuiltinContext.Provider value="automations"><RecoveryNotice slug="acme" /></BuiltinContext.Provider>);
  expect(screen.queryByTestId("automation-recovery")).toBeNull();
  cleanup();

  state.recovery = { paused: true, waiting: 2, firstExpires: "2026-12-30T10:00:00Z", revision: 7, missed: [{ sequence: 41, ticket: "AC-3", moment: "created", reason: "changed" }] };
  render(<BuiltinContext.Provider value="automations"><RecoveryNotice slug="acme" /></BuiltinContext.Provider>);
  expect(screen.getByRole("alert")).toHaveTextContent("Automation rules are paused");
  expect(screen.getByText(/^From 30 Dec.* on, the first waiting event is too old/)).toBeInTheDocument();
  expect(screen.getByText("2 waiting")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Dismiss event 41" }));
  expect(mutate).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Confirm" }));
  expect(mutate.mock.calls[0][0]).toEqual({ sequence: 41, revision: 7 });
});
