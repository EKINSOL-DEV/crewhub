/* CL-969: one thread. What somebody typed is never lost, and the line under the own message says what the server says. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import NewThreadPage from "@plugins/threads/web/New";
import { Messages } from "@plugins/threads/web/Thread";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", async (real) => ({ ...(await real<object>()), api: { get, post, put: vi.fn(), del: vi.fn() } }));
vi.mock("../state/session", () => ({ useSession: () => ({ principal: { id: "pp_jo" }, isAdmin: true, status: "authed" }) }));
vi.mock("@plugins/threads/web/parts", async (real) => ({ ...(await real<object>()), Frame: ({ children }: { children: (archived: null) => unknown }) => children(null) })); // the project's bar around it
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

it("empties the fields of what was sent only: what was typed meanwhile stays", async () => {
  show();
  const type = (name: string, value: string) => fireEvent.change(screen.getByRole("textbox", { name }), { target: { value } });
  const press = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
  const sending = () => { let end = { ok: () => {}, no: () => {} }; post.mockReturnValueOnce(new Promise((ok, no) => { end = { ok: () => ok({}), no: () => no(new ApiError(0, "network", "no answer")) }; })); press("Send"); return end; };
  const field = await screen.findByRole("textbox", { name: "Message" });
  type("Message", "First");
  press("Add details");
  type("Details", "He comes at 08:00.");
  let sent = sending();
  await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  type("Message", "First and a second thought");
  type("Details", "He comes at 08:00. Or at 09:00.");
  await act(async () => sent.no());
  await screen.findByText("Not sent. There is no connection. Your text is kept.");
  expect([field, screen.getByRole("textbox", { name: "Details" })].map((x) => (x as HTMLTextAreaElement).value)).toEqual(["First and a second thought", "He comes at 08:00. Or at 09:00."]);
  sent = sending();
  await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(2));
  type("Message", "First and a second thought And a third");
  type("Details", "Something else"); // not what was sent with more behind it: it stays whole
  await act(async () => sent.ok());
  await vi.waitFor(() => expect(field).toHaveValue("And a third"));
  expect(screen.getByRole("textbox", { name: "Details" })).toHaveValue("Something else");
  type("Message", "Yes");
  sent = sending();
  await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(3));
  type("Message", "Yesterday was better"); // another text that happens to begin alike
  await act(async () => sent.ok());
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
  expect(field).toHaveValue("Yesterday was better");
  sent = sending();
  await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(4));
  await act(async () => sent.ok());
  await vi.waitFor(() => expect(field).toHaveValue(""));
  expect(screen.queryByRole("textbox", { name: "Details" })).toBeNull();
});

it.each([
  [{ leadTold: false, leadReadTo: 0 }, "It is in Threads. Press lead has not been told yet."],
  [{ leadTold: true, leadReadTo: 0 }, "Press lead has been told, but has not read it yet."],
  [{ leadTold: true, leadReadTo: 1 }, "Press lead has read it. No answer yet."],
])("says under the own message how far it came: %o", async (more, line) => {
  show(more);
  expect((await screen.findByTestId("thread-way")).textContent).toBe(line);
});

it("opens at the first new message and counts as read only what has been on the screen", async () => {
  const some = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => ({ number: from + i, author: lead, outside: false, spoken: `Number ${from + i}`, longer: "", createdAt: "2026-12-25T10:00:00Z" }));
  let earlier = () => {}, up = 0; // a message is 100 high; the window shows 768 of them
  const older = new Promise<void>((r) => { earlier = r; });
  get.mockImplementation(async (path: string) => {
    if (!path.startsWith("/api/threads/")) return { agents: [] };
    const after = Number(/after=(\d+)/.exec(path)?.[1] ?? 50);
    if (after < 50) await older;
    return { ...answer({ messages: 100, readTo: 10, unread: 90, lastAuthor: lead }), messages: some(after + 1, after + 50) };
  });
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) { const top = (Number(this.getAttribute("data-number") ?? 1000) - 1) * 100 - up; return { top, bottom: top + 100 } as DOMRect; });
  const opened: (string | null)[] = [];
  Element.prototype.scrollIntoView = function (this: Element) { opened.push(this.getAttribute("data-number")); up = 1000; };
  post.mockResolvedValue(undefined);
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></QueryClientProvider>);
  await screen.findByText("Number 100");
  vi.useFakeTimers();
  await act(async () => { fireEvent.scroll(document); await vi.advanceTimersByTimeAsync(400); });
  expect([opened, post.mock.calls]).toEqual([[], []]); // 11 to 50 are not here yet
  vi.useRealTimers();
  await act(async () => earlier());
  await screen.findByText("Number 11");
  expect(opened).toEqual(["11"]);
  vi.useFakeTimers();
  await act(async () => { fireEvent.scroll(document); await vi.advanceTimersByTimeAsync(400); });
  expect(post.mock.calls).toEqual([["/api/threads/th_1/read", { readFrom: 1, readTo: 18 }]]);
  up = 9200; // a jump to the end, over 19 to 92
  await act(async () => { fireEvent.scroll(document); await vi.advanceTimersByTimeAsync(400); });
  expect(post).toHaveBeenCalledTimes(1);
  vi.useRealTimers();
});

it("an answer after a row of my own messages counts as read, and with nothing new nothing earlier is fetched", async () => {
  const open = async (unread: number) => {
    const some = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => ({ number: from + i, author: from + i === 100 && unread ? lead : jo, outside: false, spoken: `Number ${from + i}`, longer: "", createdAt: "2026-12-25T10:00:00Z" }));
    get.mockReset().mockImplementation((path: string) => {
      const after = Number(/after=(\d+)/.exec(path)?.[1] ?? 50);
      return Promise.resolve(path.startsWith("/api/threads/") ? { ...answer({ messages: 100, readTo: 1, unread }), messages: some(after + 1, after + 50) } : { agents: [] });
    });
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) { const top = (Number(this.getAttribute("data-number") ?? 1000) - 95) * 100; return { top, bottom: top + 100 } as DOMRect; });
    post.mockReset().mockResolvedValue(undefined);
    const page = render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></QueryClientProvider>);
    await screen.findByText(unread ? "Number 2" : "Number 100");
    vi.useFakeTimers();
    await act(async () => { fireEvent.scroll(document); await vi.advanceTimersByTimeAsync(400); });
    vi.useRealTimers();
    page.unmount();
    return [post.mock.calls, get.mock.calls.filter(([path]) => String(path).includes("after=")).length > 0];
  };
  expect(await open(1)).toEqual([[["/api/threads/th_1/read", { readFrom: 1, readTo: 100 }]], true]);
  expect(await open(0)).toEqual([[], false]);
});

it("takes no more words while a new thread is being saved, and gives the fields back when it was not", async () => {
  get.mockResolvedValue({ threads: [], nextCursor: null, outside: false });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter initialEntries={["/p/acme/threads/new"]}><BuiltinContext.Provider value="threads"><Routes><Route path="/p/:slug/threads/new" element={<NewThreadPage />} /></Routes></BuiltinContext.Provider></MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Add details" }));
  const fields = ["Title", "Message", "Details"].map((name) => screen.getByRole("textbox", { name }));
  for (const field of fields) fireEvent.change(field, { target: { value: "Paper" } });
  let no = () => {};
  post.mockReturnValueOnce(new Promise((_, fail) => { no = () => fail(new ApiError(0, "network", "no answer")); }));
  fireEvent.click(screen.getByRole("button", { name: "Start thread" }));
  await vi.waitFor(() => { for (const field of fields) expect(field).toHaveAttribute("readonly"); });
  await act(async () => no());
  await vi.waitFor(() => { for (const field of fields) expect(field).not.toHaveAttribute("readonly"); });
  for (const field of fields) expect(field).toHaveValue("Paper");
});
