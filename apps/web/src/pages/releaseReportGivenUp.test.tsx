/* CL-955: a report that was given up is said on the page of its release; only an admin has the button, and what is in the way stands beside it. */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

const write = vi.fn();
let isAdmin = true;
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin, status: "authed", principal: null }) }));
vi.mock("../api/releases", async (orig) => ({ ...((await orig()) as object), useWriteReleaseReport: () => ({ mutate: write, isPending: false }) }));

import { ApiError } from "../api/client";
import { ToastProvider } from "../components/Toast";
import { ReportGivenUp } from "./Release";

afterEach(() => { cleanup(); vi.clearAllMocks(); isAdmin = true; });
const page = (blocked: string | null | undefined) =>
  render(<ToastProvider><ReportGivenUp slug="p" release={{ id: "rl_1", reportGivenUp: blocked === undefined ? null : { since: "2025-03-08T12:00:00Z", blocked } } as never} /></ToastProvider>);
const button = () => screen.queryByRole("button", { name: "Write the report" });

it("says since when, and an admin has the report written", () => {
  page(null);
  expect(screen.getByText(/gave it up on 8 Mar 2025/)).toBeInTheDocument();
  fireEvent.click(button()!);
  expect(write).toHaveBeenCalledTimes(1);
  act(() => write.mock.calls[0]?.[1].onError(new ApiError(503, "unavailable", "server words", { reason: "not_written" })));
  expect(screen.getByText("The report could not be written now. Try again later.")).toBeInTheDocument();
});

it("says why it cannot be written, beside a button that does nothing", () => {
  page("plugin_removed");
  expect(button()).toBeDisabled();
  expect(button()).toHaveAccessibleDescription(/Release reports is removed/);
});

it("shows no button to a member, and nothing for a release whose report was not given up", () => {
  isAdmin = false;
  page(null);
  expect(screen.getByText(/gave it up on/)).toBeInTheDocument();
  expect(button()).toBeNull();
  cleanup();
  page(undefined);
  expect(screen.queryByText(/gave it up on/)).toBeNull();
});
