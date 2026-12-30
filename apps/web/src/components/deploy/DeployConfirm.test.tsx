/* CL-947: the window shows the commit, sends exactly what it showed, and stays open with the new one when the branch moved. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url), post: (url: string, body: unknown) => post(url, body) } }));
vi.mock("../Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));

import { ApiError } from "../../api/client";
import { DeployConfirm } from "./DeployColumn";

afterEach(() => { cleanup(); vi.resetAllMocks(); });
const next = (sha: string, title: string) => ({ repo: "acme/app", branch: "main", commit: { sha: sha.repeat(40), title, committedAt: null }, first: false, change: null, age: null, tickets: [{ ticketId: "t1", key: "P-1", title: "One" }] });
const open = (onClose = vi.fn()) => {
  render(<QueryClientProvider client={new QueryClient()}><DeployConfirm slug="p" onClose={onClose} /></QueryClientProvider>);
  return onClose;
};
const submit = () => screen.getByTestId<HTMLButtonElement>("deploy-confirm-submit");

it("sends the commit that was shown, and shows the new one when the branch moved", async () => {
  get.mockResolvedValueOnce(next("a", "First")).mockResolvedValueOnce(next("b", "Second"));
  post.mockRejectedValueOnce(new ApiError(409, "head_moved", "moved")).mockResolvedValueOnce({ deploy: { id: "d" } });
  const onClose = open();
  expect(submit().disabled).toBe(true); /* nothing is shown yet */
  await screen.findByText("First");
  fireEvent.click(submit());
  await screen.findByText("Second");
  expect(screen.getByTestId("deploy-moved-on")).toBeTruthy();
  expect(screen.queryByTestId("deploy-tickets-moved")).toBeNull(); /* the tickets are the same */
  expect(screen.queryByText("First")).toBeNull();
  expect(onClose).not.toHaveBeenCalled();
  expect(post).toHaveBeenCalledTimes(1); /* the owner presses again, not the window */
  fireEvent.click(submit());
  await waitFor(() => expect(onClose).toHaveBeenCalled());
  expect(post.mock.calls.map(([, body]) => body)).toEqual(["a", "b"].map((x) => ({ repo: "acme/app", branch: "main", sha: x.repeat(40), tickets: ["t1"] })));
});

it("puts a note with what changed: the tickets, or the tickets and the commit", async () => {
  const more = (sha: string) => ({ ...next(sha, "Now"), tickets: [...next(sha, "").tickets, { ticketId: "t2", key: "P-2", title: "Two" }] });
  for (const [code, sha, commit] of [["tickets_changed", "a", false], ["head_moved", "b", true]] as const) { /* the server names only the first difference */
    get.mockResolvedValueOnce(next("a", "First")).mockResolvedValueOnce(more(sha));
    post.mockRejectedValueOnce(new ApiError(409, code, "changed"));
    open();
    await screen.findByText("First");
    fireEvent.click(submit());
    await screen.findByText("Now");
    expect(screen.getByTestId("deploy-tickets-moved").nextElementSibling).toBe(screen.getByTestId("deploy-confirm-tickets"));
    expect(screen.queryByTestId("deploy-moved-on") !== null).toBe(commit);
    cleanup();
  }
});

it("cannot be pressed without a commit, and can ask again", async () => {
  get.mockResolvedValueOnce({ ...next("a", ""), commit: null }).mockResolvedValueOnce(next("a", "First"));
  open();
  const again = await screen.findByTestId("deploy-next-again");
  expect(submit().disabled).toBe(true);
  fireEvent.click(again);
  await screen.findByText("First");
  expect(submit().disabled).toBe(false);
});

it("says what changed since the last time, by whom, and that the commit is older", async () => {
  const step = { kind: "branch", before: "main", after: "release", by: { id: "x", kind: "agent", displayName: "Cards lead" }, onBehalfOf: { id: "o", kind: "user", displayName: "Alice" }, at: "2020-12-21T14:05:00Z" };
  get.mockResolvedValueOnce({ ...next("a", "First"), branch: "release", age: "older", change: { fromRepo: "acme/app", fromBranch: "main", steps: [step] } });
  open();
  const text = (await screen.findByTestId("deploy-since-last")).textContent;
  expect(text).toContain("from acme/app at main to acme/app at release");
  expect(text).toMatch(/Branch from main to release, by Cards lead on behalf of Alice, 21 Dec 2020 at/);
  expect(text).toContain("made before the last one that was put live and checked");
});
