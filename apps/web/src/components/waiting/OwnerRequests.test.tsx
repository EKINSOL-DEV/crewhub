/* CL-958: one list of the requests of all agents, for the owner only, with the cards of the chat. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(async () => ({})) }));
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, ...api } }; });
const session = vi.hoisted(() => ({ isOwner: true }));
vi.mock("../../state/session", () => ({ useSession: () => session }));
import { OPEN_CHAT_EVENT } from "../bubbles/queries";
import { OwnerRequests } from "./OwnerRequests";

const base = { agentName: "Lead", action: "repos.patch", text: "", facts: [{ name: "To", value: "release" }], onlyDecline: null, messageAt: "2026-01-01T09:50:00Z" };
const later = { ...base, id: "r1", messageId: "m1", agent: "web-lead", target: "alpha", project: "alpha", expiresAt: "2026-01-02T09:50:00Z" };
const sooner = { ...base, id: "r2", messageId: "m2", agent: "map-lead", target: "all agents", project: null, expiresAt: "2026-01-02T08:00:00Z" };
const confirmed = { ...base, id: "r3", messageId: "m3", agent: "gone-lead", target: "beta", project: "all projects", confirmedAt: "2026-01-01T10:00:00Z", expiresAt: "2026-01-01T11:00:00Z", overdue: false };
let lists: { requests: object[]; confirmed: object[] };

beforeEach(() => {
  vi.useFakeTimers({ now: new Date("2026-01-01T10:10:00Z") });
  session.isOwner = true;
  lists = { requests: [later, sooner], confirmed: [confirmed] };
  api.get.mockImplementation(async (path: string) => path === "/api/delegations/pending" ? lists : path === "/api/agents" ? { agents: ["web-lead", "map-lead"].map((id) => ({ id, displayName: id, role: "lead", disabled: false })) } : { feature: { key: "bubbles", value: true } });
});
afterEach(() => { cleanup(); vi.clearAllMocks(); vi.useRealTimers(); });
const wait = (ms = 1100) => act(() => vi.advanceTimersByTimeAsync(ms));
const show = async () => { render(<QueryClientProvider client={new QueryClient()}><OwnerRequests /></QueryClientProvider>); await wait(); };

it("shows what waits and what is not used yet, of every agent, with the project and the times", async () => {
  await show();
  const text = screen.getByTestId("owner-requests").textContent!;
  expect(screen.getAllByTestId("request-card").map((card) => within(card).getByText(/asks, acting for you/).textContent)).toEqual([expect.stringContaining("map-lead"), expect.stringContaining("web-lead")]);
  for (const words of ["Project: alpha", "Not about one project", "Project: all projects", "Asked after your message of", "You can confirm it until", "You confirmed this for gone-lead"]) expect(text).toContain(words);
});

it("Confirm, Decline and Withdraw are the calls of the chat, and the list follows", async () => {
  await show();
  const [first, second] = screen.getAllByTestId("request-card");
  fireEvent.click(within(first).getByRole("button", { name: "Decline" }));
  fireEvent.click(within(second).getByRole("button", { name: "Confirm" }));
  fireEvent.click(screen.getByRole("button", { name: "Withdraw" }));
  await wait(10);
  expect(api.post.mock.calls.map(([path]: unknown[]) => path)).toEqual(["/api/delegations/r2/decline", "/api/delegations/r1/confirm", "/api/delegations/r3/withdraw"]);
  lists = { requests: [], confirmed: [] };
  await wait(15_000);
  expect(screen.queryAllByTestId("request-card")).toEqual([]);
  expect(screen.getByText("No request waits for you.")).toBeTruthy();
});

it("leads to the request in its chat, where that chat can be opened", async () => {
  await show();
  const asked: unknown[] = [];
  const listen = (e: Event) => asked.push((e as CustomEvent).detail);
  window.addEventListener(OPEN_CHAT_EVENT, listen);
  expect(screen.queryByRole("button", { name: /in the chat with gone-lead/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show in the chat with web-lead: alpha" }));
  window.removeEventListener(OPEN_CHAT_EVENT, listen);
  expect(asked).toEqual([{ agentId: "web-lead", requestId: "r1" }]);
});

it("asks for nothing and shows nothing to anybody else", async () => {
  session.isOwner = false;
  await show();
  expect(api.get).not.toHaveBeenCalled();
  expect(document.body.textContent).toBe("");
});

it("opens at the first request and stays there, also when one is confirmed while others wait", async () => {
  const scrolled = vi.fn();
  Element.prototype.scrollIntoView = scrolled;
  await show();
  lists = { requests: [later], confirmed: [confirmed, { ...confirmed, id: "r2" }] };
  await wait(15_000);
  expect(screen.getAllByTestId("confirmed-request").length).toBe(2);
  expect(scrolled).not.toHaveBeenCalled();
  Reflect.deleteProperty(Element.prototype, "scrollIntoView");
});
