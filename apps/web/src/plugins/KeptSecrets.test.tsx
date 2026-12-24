/* CL-939: a stored secret that no running plugin reads is named, and removed only after the question is answered. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

const calls: unknown[] = [];
const said: string[] = [];
const state: { error: Error | null } = { error: null };
vi.mock("../api/plugins", () => ({
  useRemoveKeptSecret: () => ({
    error: state.error, isPending: false, reset: () => undefined,
    mutate: (one: unknown, then: { onSuccess: () => void }) => { calls.push(one); if (!state.error) then.onSuccess(); },
  }),
}));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: (text: string) => said.push(text) }) }));

import { KeptSecrets } from "./KeptSecrets";

const secrets = [
  { pluginId: "old", name: "token", running: false },
  { pluginId: "runs", name: "before", running: true },
];
beforeEach(() => {
  calls.length = 0; said.length = 0; state.error = null;
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) { this.open = false; };
});

it("names each secret and its plugin, and removes one only after the question", () => {
  render(<KeptSecrets secrets={secrets} />);
  expect(within(screen.getByTestId("kept-old-token")).getByText("Plugin not running")).toBeInTheDocument();
  expect(within(screen.getByTestId("kept-runs-before")).getByText("Not used by the plugin")).toBeInTheDocument();
  const button = screen.getByRole("button", { name: "Remove token, of the plugin old" });
  fireEvent.click(button);
  expect(calls).toEqual([]);
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(calls).toEqual([]);
  fireEvent.click(button);
  expect(screen.getByRole("dialog")).toHaveTextContent("Remove the secret token?");
  expect(screen.getByRole("dialog")).toHaveTextContent("An older backup can still hold it, encrypted.");
  expect(screen.getByRole("dialog")).toHaveTextContent("If the plugin needs it again later, you have to enter it again.");
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
  expect(calls).toEqual([secrets[0]]);
  expect(said).toEqual(["token removed"]);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("a removal that failed stays open and says so; without such secrets there is no card", () => {
  state.error = new Error("no");
  const { rerender } = render(<KeptSecrets secrets={secrets} />);
  fireEvent.click(screen.getByRole("button", { name: "Remove token, of the plugin old" }));
  fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove" }));
  expect(within(screen.getByRole("dialog")).getByRole("alert")).toBeInTheDocument();
  expect(said).toEqual([]);
  rerender(<KeptSecrets secrets={[]} />);
  expect(screen.queryByTestId("plugins-kept-secrets")).toBeNull();
});
