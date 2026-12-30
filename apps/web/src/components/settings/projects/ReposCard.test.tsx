/* CL-947: choosing the repository that is put live, or saving its branch, sends what the row showed; when the server says it is
   something else by now, the list is read again and shows the new branch. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const { get, put, patch, toast } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), patch: vi.fn(), toast: vi.fn() }));
vi.mock("../../../api/client", async (orig) => ({
  ...((await orig()) as object),
  api: { get: (url: string) => get(url), put: (url: string, body: unknown) => put(url, body), patch: (url: string, body: unknown) => patch(url, body) },
}));
vi.mock("../../../api/session", () => ({ useAuthed: () => true }));
vi.mock("../../Toast", () => ({ useToast: () => ({ toast, toastError: vi.fn() }) }));

import { ApiError } from "../../../api/client";
import type { ProjectOut } from "../../../api/types";
import { ReposCard } from "./ReposCard";

afterEach(() => { cleanup(); vi.resetAllMocks(); });
const list = (defaultBranch: string, revision: number) => ({
  projectRevision: 4,
  repos: [{ id: "r1", owner: "acme", name: "app", fullName: "acme/app", url: "", defaultBranch, releaseScheme: null, versioned: false, isReleaseTarget: false, position: 1, retiredAt: null, revision }],
});
const branch = () => screen.getByLabelText<HTMLInputElement>("Default branch of acme/app");

it("sends what the row showed, and shows the new branch when it was refused", async () => {
  get.mockResolvedValueOnce(list("main", 1)).mockResolvedValue(list("dev", 2));
  put.mockRejectedValueOnce(new ApiError(409, "target_changed", "changed"));
  patch.mockResolvedValue({});
  render(<QueryClientProvider client={new QueryClient()}><ReposCard project={{ slug: "p", revision: 4 } as ProjectOut} readOnly={false} /></QueryClientProvider>);
  await waitFor(() => expect(branch().value).toBe("main"));
  fireEvent.click(screen.getByRole("button", { name: "Make acme/app the release target" }));
  await waitFor(() => expect(branch().value).toBe("dev"));
  expect(put.mock.calls[0]?.[1]).toEqual({ projectRevision: 4, repoId: "r1", seen: { repo: "acme/app", branch: "main" } });
  expect(toast).toHaveBeenCalledWith("Changed elsewhere", expect.stringContaining("reloaded"));
  fireEvent.change(branch(), { target: { value: "next" } });
  fireEvent.submit(screen.getByRole("form", { name: "Edit acme/app" }));
  await waitFor(() => expect(patch.mock.calls[0]?.[1]).toEqual({ revision: 2, defaultBranch: "next", seen: { repo: "acme/app", branch: "dev" } }));
});
