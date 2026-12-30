/* CL-949: the card of a request from a terminal login shows the lines of the server, never the stored names. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
const post = vi.hoisted(() => vi.fn(async () => ({})));
const pending = vi.hoisted(() => ({ requests: [] as unknown[] }));
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, post, get: vi.fn(async () => pending) } }; });
vi.mock("../../state/session", () => ({ useSession: () => ({ isOwner: true }) }));
vi.mock("../Toast", () => ({ useToast: () => ({ toastError: vi.fn() }) }));
import { OwnerApproval } from "./OwnerApproval";

HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) { this.open = false; };
beforeEach(() => { vi.useFakeTimers({ shouldAdvanceTime: true }); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); post.mockClear(); document.head.querySelector("[data-test]")?.remove(); });
/** A card that came up rests a moment. */
const rests = () => act(() => { vi.advanceTimersByTime(1100); });

const later = new Date(Date.now() + 600_000).toISOString();
const lines = [
  { name: "Change", value: 'Change the project "alpha": lead.' },
  { name: "Folder", value: "/home/tester/deep...", full: "/home/tester/deep/end" },
  { name: "Terminal, by the name it gave itself", value: "work laptop" },
];
const card = {
  v: 1, title: 'Change the project "alpha": lead.', lines, operation: "project.lead", target: { project: "alpha" }, warnings: [], fields: [{ name: "revision", value: 3 }], before: { lead: "worker" }, after: null,
  terminal: { label: "work laptop", labelUnverified: true, loginId: "cl_1", enrolledAt: "2026-01-02T03:04:05.000Z", loginExpiresAt: later }, requestedAt: "2026-01-02T03:04:05.000Z", expiresAt: later,
};
async function show(over: Record<string, unknown> = {}) {
  pending.requests = [{ id: "or_1", operation: "project.lead", target: "alpha", state: "pending", card: { ...card, ...over }, createdAt: "2026-01-02T03:04:05.000Z", expiresAt: later }];
  render(<QueryClientProvider client={new QueryClient()}><OwnerApproval /></QueryClientProvider>);
  const shown = await screen.findByTestId("owner-card");
  rests();
  return shown;
}
const button = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name, hidden: true });

it("shows the lines in plain words, and no stored name", async () => {
  const shown = await show();
  expect([...shown.querySelectorAll("dt")].map((dt) => dt.textContent)).toEqual(["Change", "Folder", "Terminal, by the name it gave itself", "Signed in", "Login ends", "Approve before"]);
  for (const internal of ["project.lead", "labelUnverified", "cl_1", "loginId", "revision", "null", "enrolledAt", "2026-01-02T"]) expect(shown.textContent).not.toContain(internal);
});

it("opens a text that was cut short", async () => {
  const shown = await show();
  fireEvent.click(button("Show all of it: Folder"));
  expect(shown.querySelector(".request-whole")?.textContent).toBe("/home/tester/deep/end");
});

it("a card without lines can only be declined", async () => {
  const shown = await show({ lines: undefined });
  expect(shown.textContent).toContain("This card does not say what will change. Decline it and run the command again.");
  expect([button("Approve").disabled, button("Decline").disabled]).toEqual([true, false]);
});

/* The dialog is a box of 100 high that scrolls; the text of the card is `tall` high, the buttons stand below it. */
function inDialog(tall: number) {
  const style = document.head.appendChild(document.createElement("style"));
  style.dataset.test = "";
  style.textContent = ".owner-dialog { overflow-y: auto; }";
  const box = () => document.querySelector<HTMLElement>(".owner-dialog")!;
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(100);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(20);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.classList.contains("owner-dialog")) return new DOMRect(0, 0, 10, 100);
    const top = -(box()?.scrollTop ?? 0);
    if (this.classList.contains("notice-actions")) return new DOMRect(0, top + tall, 10, 20);
    return new DOMRect(0, this.classList.contains("notice-text") ? top : top + tall, 10, 0);
  });
  return { scrollTo: (y: number) => { box().scrollTop = y; fireEvent.scroll(box()); rests(); } };
}
const uncut = lines.filter((line) => !line.full);

it("Approve works only after the whole card was in view; Decline always", async () => {
  const { scrollTo } = inDialog(250);
  await show({ lines: uncut });
  expect([button("Approve").disabled, button("Decline").disabled]).toEqual([true, false]);
  scrollTo(90);
  expect(button("Approve").disabled).toBe(true);
  scrollTo(170);
  expect(button("Approve").disabled).toBe(false);
  fireEvent.click(button("Approve"));
  await act(async () => { await vi.advanceTimersByTimeAsync(10); });
  expect(post).toHaveBeenCalledWith("/api/owner-requests/or_1/approve");
});

it("lines that were jumped over do not count, and the sentence reads on to the end", async () => {
  const { scrollTo } = inDialog(400);
  await show({ lines: uncut });
  scrollTo(320);
  expect(button("Approve").disabled).toBe(true);
  for (let i = 0; i < 12 && button("Approve").disabled; i++) { fireEvent.click(button("Read to the end first")); rests(); rests(); }
  expect(button("Approve").disabled).toBe(false);
  expect(post).not.toHaveBeenCalled();
});

it("a text that is cut short must be open first", async () => {
  await show();
  expect(button("Approve").disabled).toBe(true);
  fireEvent.click(button("Show all of it: Folder"));
  rests();
  expect(button("Approve").disabled).toBe(false);
});

it("the sentence says what is left: lines below, or only a text that is cut short", async () => {
  const { scrollTo } = inDialog(250);
  await show();
  expect(screen.queryByText("Show the cut lines first")).toBeNull();
  expect(button("Read to the end first").disabled).toBe(false);
  scrollTo(90);
  scrollTo(170);
  expect(screen.queryByText("Read to the end first")).toBeNull();
  expect(button("Approve").disabled).toBe(true);
  fireEvent.click(button("Show the cut lines first"));
  rests();
  expect(button("Approve").disabled).toBe(false);
});
