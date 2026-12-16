/* CL-835: the delete confirmation of a release is bound to the release it opened for. The page reuses its delete row when it moves from one release to
   another; two releases can have the same revision, so a revision alone does not tell them apart. An open confirmation must never delete the second one. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

const remove = vi.fn();
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: true, status: "authed", principal: null }) }));
vi.mock("../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../api/releases", async (orig) => ({
  ...((await orig()) as object),
  useDeleteRelease: (_slug: string, id: string) => ({ mutate: (revision: number) => remove(id, revision), isPending: false }),
}));

import { DeleteRow } from "./Release";

afterEach(() => { cleanup(); vi.clearAllMocks(); });
const draft = (id: string) => ({ id, state: "draft", frozen: false, deletedAt: null, revision: 5 }) as never;

it("an open confirmation never deletes another release with the same revision", async () => {
  const user = userEvent.setup();
  const client = new QueryClient();
  const page = (release: never) => <QueryClientProvider client={client}><MemoryRouter><DeleteRow release={release} slug="p" /></MemoryRouter></QueryClientProvider>;
  const { rerender } = render(page(draft("rl_1")));
  await user.click(screen.getByRole("button", { name: /delete draft/i }));
  expect(screen.getByRole("button", { name: /^confirm$/i })).toBeTruthy();
  rerender(page(draft("rl_2")));  // the person moves to the next release with the question still open
  const confirm = screen.queryByRole("button", { name: /^confirm$/i });
  if (confirm) await user.click(confirm);
  expect(remove).not.toHaveBeenCalled();
  expect(confirm).toBeNull();
});
