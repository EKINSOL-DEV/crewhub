/* CL-949: a confirmed request that nobody used yet stays in view, with its end and Withdraw. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
const post = vi.hoisted(() => vi.fn());
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, post } }; });
import type { ConfirmedRequest } from "../../api/types";
import { ConfirmedRequests } from "./ConfirmedRequests";

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); post.mockReset(); vi.useRealTimers(); });
/** A button that came up rests a moment. */
const rests = () => act(() => vi.advanceTimersByTimeAsync(1000));
const request: ConfirmedRequest = { id: "r1", messageId: "m1", agent: "web-lead", agentName: "Lead", action: "repos.patch", target: "alpha", text: "", facts: [{ name: "To", value: "release", full: null }], onlyDecline: null, confirmedAt: "2026-01-01T10:00:00Z", expiresAt: "2026-01-01T11:00:00Z", overdue: false, project: "alpha", messageAt: "2026-01-01T09:50:00Z" };
const page = (requests: ConfirmedRequest[]) => <QueryClientProvider client={new QueryClient()}><ConfirmedRequests requests={requests} /></QueryClientProvider>;
const button = () => screen.queryByRole<HTMLButtonElement>("button", { name: "Withdraw" });

it("says until when it can be used; after that it says so, and Withdraw stays", async () => {
  const view = render(page([request]));
  expect(screen.getByText(/web-lead has not used this yet\. It can until/)).toBeTruthy();
  view.rerender(page([{ ...request, overdue: true }]));
  expect(screen.getByText(/no longer valid here/)).toBeTruthy();
  await rests();
  expect(button()?.disabled).toBe(false);
});

it.each([["withdrawn", /^You withdrew this/], ["used", /^Too late/], ["expired", /^The time was already over/]])("a withdraw that ends as %s says so, also when the list has let it go", async (outcome, words) => {
  post.mockResolvedValue({ outcome });
  const view = render(page([request]));
  await rests();
  fireEvent.click(button()!);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(button()).toBeNull();
  view.rerender(page([]));
  expect(post).toHaveBeenCalledWith("/api/delegations/r1/withdraw");
  expect(screen.getAllByText(words).length).toBeGreaterThan(0);
});

it("a withdraw that did not arrive says that the lead can still use it", async () => {
  post.mockRejectedValue(new Error("offline"));
  render(page([request]));
  await rests();
  fireEvent.click(button()!);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(screen.getByRole("alert")).toHaveTextContent("web-lead may still use it");
  expect(button()?.disabled).toBe(false);
});
