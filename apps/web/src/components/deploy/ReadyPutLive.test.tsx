/* CL-960: the phone's board has the same way to put live, for the owner only, and says why when it cannot be pressed. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const session = vi.hoisted(() => ({ isOwner: true, status: "authed" }));
const get = vi.hoisted(() => vi.fn());
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get } }));
vi.mock("../../state/session", async (orig) => ({ ...((await orig()) as object), useSession: () => session, useAuthed: () => true }));
vi.mock("../Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));

import { ReadyPutLive } from "./DeployColumn";

afterEach(cleanup);
const show = (count: number) => {
  get.mockImplementation((url: string) => Promise.resolve(url.includes("next") ? { repo: "acme/app", branch: "main", commit: { sha: "a".repeat(40), title: "First", committedAt: null }, first: false, change: null, age: null, tickets: [] } : url.includes("repos") ? { repos: [{ id: "r1", isReleaseTarget: true, retiredAt: null }] } : { deploy: null, deploys: [] }));
  return render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ReadyPutLive slug="p" count={count} /></QueryClientProvider>);
};
const button = () => screen.getByTestId<HTMLButtonElement>("deploy-open");

it("opens the window with the commit, and gives the focus back", async () => {
  show(1);
  await waitFor(() => expect(button().disabled).toBe(false));
  fireEvent.click(button());
  expect(await screen.findByText("First")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("deploy-confirm-cancel"));
  expect(screen.queryByTestId("deploy-confirm")).toBeNull();
  expect(button()).toHaveFocus();
});

it("without a ticket it says why, and somebody else than the owner sees nothing", async () => {
  const { unmount } = show(0);
  await waitFor(() => expect(screen.getByTestId("deploy-reason").textContent).toBe("No ticket is ready to put live."));
  expect(button().disabled).toBe(true);
  unmount();
  session.isOwner = false;
  show(1);
  expect(screen.queryByTestId("deploy-open")).toBeNull();
});
