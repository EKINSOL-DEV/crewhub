/* CL-969: one thread. What somebody typed is never lost, and the line under the own message says what the server says. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import { Messages } from "@plugins/threads/web/Thread";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", async (real) => ({ ...(await real<object>()), api: { get, post, put: vi.fn(), del: vi.fn() } }));
vi.mock("../state/session", () => ({ useSession: () => ({ principal: { id: "pp_jo" }, isAdmin: true, status: "authed" }) }));
vi.mock("../api/session", async (real) => ({ ...(await real<object>()), useAuthed: () => true }));

import { ApiError } from "../api/client";
import { BuiltinContext } from "./builtinPage";

const jo = { id: "pp_jo", kind: "person", displayName: "Jo" }, lead = { id: "press-lead", kind: "agent", displayName: "Press lead" };
const answer = (more: object) => ({
  thread: { id: "th_1", title: "Paper", author: jo, createdAt: "2026-12-25T10:00:00Z", lastMessageAt: "2026-12-25T10:00:00Z", messages: 1, lastAuthor: jo, lastSpoken: "Is it there?", unread: 0, readTo: 1, outside: false, lead, leadTold: false, leadReadTo: 0, ...more },
  messages: [{ number: 1, author: jo, outside: false, spoken: "Is it there?", longer: "", createdAt: "2026-12-25T10:00:00Z" }], more: false,
});
const show = (more: object = {}) => {
  get.mockImplementation((path: string) => Promise.resolve(path.startsWith("/api/threads/") ? answer(more) : { agents: [] }));
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></QueryClientProvider>,
  );
};
beforeEach(() => { post.mockReset(); Element.prototype.scrollIntoView = vi.fn(); });

it("keeps the text in the field when it could not be sent, and says why", async () => {
  show();
  const field = await screen.findByRole("textbox", { name: "Message" });
  fireEvent.change(field, { target: { value: "I will ask." } });
  post.mockRejectedValueOnce(new ApiError(0, "network", "no answer"));
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText("Not sent. There is no connection. Your text is kept.")).toBeInTheDocument();
  expect(field).toHaveValue("I will ask.");
  post.mockRejectedValueOnce(new ApiError(429, "outside_limit", "Not saved. You may write 20 an hour."));
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByText("Not saved. You may write 20 an hour.")).toBeInTheDocument();
  expect(field).toHaveValue("I will ask.");
  expect(post.mock.calls[0]).toEqual(post.mock.calls[1]); // the same id again: what did arrive is not saved twice
});

it.each([
  [{ leadTold: false, leadReadTo: 0 }, "It is in Threads. Press lead has not been told yet."],
  [{ leadTold: true, leadReadTo: 0 }, "Press lead has been told, but has not read it yet."],
  [{ leadTold: true, leadReadTo: 1 }, "Press lead has read it. No answer yet."],
])("says under the own message how far it came: %o", async (more, line) => {
  show(more);
  expect((await screen.findByTestId("thread-way")).textContent).toBe(line);
});

it("marks nothing as read while older new messages are not on the page", async () => {
  const some = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => ({ number: from + i, author: lead, outside: false, spoken: `Number ${from + i}`, longer: "", createdAt: "2026-12-25T10:00:00Z" }));
  let last = 100;
  get.mockImplementation((path: string) => {
    const after = Number(/after=(\d+)/.exec(path)?.[1] ?? last - 50), limit = Number(/limit=(\d+)/.exec(path)?.[1]);
    return Promise.resolve(path.startsWith("/api/threads/") ? { ...answer({ messages: last, readTo: 10, unread: last - 10, lastAuthor: lead }), messages: some(after + 1, Math.min(last, after + limit)) } : { agents: [] });
  });
  post.mockResolvedValue(undefined);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></QueryClientProvider>);
  await screen.findByText("Number 100");
  last = 101; // a new one comes in
  await act(() => qc.invalidateQueries());
  await screen.findByText("Number 101");
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Show earlier messages" }));
  await screen.findByText("Number 11");
  await waitFor(() => expect(post).toHaveBeenCalledWith("/api/threads/th_1/read", { readFrom: 2, readTo: 101 }));
});
