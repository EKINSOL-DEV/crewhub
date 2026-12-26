/* CL-969: one thread. What somebody typed is never lost, and the line under the own message says what the server says. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, expect, it, vi } from "vitest";
import ThreadsPage from "@plugins/threads/web/List";
import NewThreadPage from "@plugins/threads/web/New";
import { Messages } from "@plugins/threads/web/Thread";

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock("../api/client", async (real) => ({ ...(await real<object>()), api: { get, post, put: vi.fn(), del: vi.fn() } }));
vi.mock("../state/session", () => ({ useSession: () => ({ principal: { id: "pp_jo" }, isAdmin: true, status: "authed" }) }));
vi.mock("@plugins/threads/web/parts", async (real) => ({ ...(await real<object>()), Frame: ({ children }: { children: (archived: null) => unknown }) => children(null) })); // the project's bar around it
vi.mock("../api/session", async (real) => ({ ...(await real<object>()), useAuthed: () => true }));

import { ApiError } from "../api/client";
import { ToastProvider } from "../components/Toast";
import { BuiltinContext } from "./builtinPage";

const jo = { id: "pp_jo", kind: "person", displayName: "Jo" }, lead = { id: "press-lead", kind: "agent", displayName: "Press lead" };
const answer = (more: object) => ({
  thread: { id: "th_1", title: "Paper", author: jo, createdAt: "2026-12-25T10:00:00Z", lastMessageAt: "2026-12-25T10:00:00Z", messages: 1, lastAuthor: jo, lastSpoken: "Is it there?", unread: 0, readTo: 1, outside: false, lead, leadTold: false, leadReadTo: 0, titleErased: null, lastErased: false, closed: null, canClose: false, canErase: false, found: null, ...more },
  messages: [{ number: 1, author: jo, outside: false, spoken: "Is it there?", longer: "", createdAt: "2026-12-25T10:00:00Z" }], more: false,
});
const show = (more: object = {}) => {
  get.mockImplementation((path: string) => Promise.resolve(path.startsWith("/api/threads/") ? answer(more) : { agents: [] }));
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>,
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
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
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
    const page = render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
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
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter initialEntries={["/p/acme/threads/new"]}><BuiltinContext.Provider value="threads"><Routes><Route path="/p/:slug/threads/new" element={<NewThreadPage />} /></Routes></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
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

const wrap = (page: React.ReactNode, at = "/p/acme/threads") => render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter initialEntries={[at]}><BuiltinContext.Provider value="threads"><Routes><Route path="/p/:slug/threads" element={page} /></Routes></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);

it("closes with the last message that is here, and in a closed thread the typed text stays and cannot be sent", async () => {
  let closed: object | null = null;
  get.mockImplementation((path: string) => Promise.resolve(path.startsWith("/api/threads/") ? answer({ canClose: true, closed }) : { agents: [] }));
  post.mockImplementation((path: string) => { closed = path.endsWith("/close") ? { by: jo, at: "2026-12-25T11:00:00Z" } : null; return Promise.resolve({}); });
  wrap(<Messages id="th_1" slug="acme" archived={false} />);
  fireEvent.change(await screen.findByRole("textbox", { name: "Message" }), { target: { value: "Half a thought" } });
  fireEvent.click(screen.getByRole("button", { name: "Close thread" }));
  expect(await screen.findByText(/^Jo closed this thread, /)).toBeInTheDocument();
  expect(post).toHaveBeenCalledWith("/api/threads/th_1/close", { seen: 1 });
  expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("Half a thought");
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox", { name: "Message" }), { target: { value: "" } });
  expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Open again" }));
  expect(await screen.findByRole("textbox", { name: "Message" })).toBeInTheDocument();
});

it("asks before it erases, and the erased text is gone from the page", async () => {
  let erased: object | null = null;
  get.mockImplementation((path: string) => {
    const it = answer({ canErase: true });
    return Promise.resolve(path.startsWith("/api/threads/") ? { ...it, messages: [{ ...it.messages[0], erased, spoken: erased ? "" : "Is it there?" }] } : { agents: [] });
  });
  post.mockImplementation(() => { erased = { by: "Jo", at: "2026-12-25T11:00:00Z" }; return Promise.resolve(undefined); });
  wrap(<Messages id="th_1" slug="acme" archived={false} />);
  const more = await screen.findByRole("button", { name: "Actions for message 1 of Jo" });
  expect(screen.queryByRole("menuitem")).toBeNull(); // not in the open
  const ask = () => { fireEvent.click(more); fireEvent.click(screen.getByRole("menuitem", { name: "Erase its text…" })); };
  ask();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(more).toHaveFocus();
  ask();
  expect(screen.getByText("Erase the text of this message for good? The details go too. This cannot be undone.")).toBeInTheDocument();
  expect(post).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Erase for good" }));
  expect(await screen.findByText(/^The text of this message was erased by Jo, /)).toBeInTheDocument();
  expect(post.mock.calls.map(([path]) => path)).toEqual(["/api/threads/th_1/messages/1/erase"]);
  expect(screen.queryByText("Is it there?")).toBeNull();
  await vi.waitFor(() => expect(screen.getByRole("article", { name: "Jo" })).toHaveFocus()); // the menu it came from is gone
});

it("gives the title the focus when it was erased, also when the page hears of it before the answer", async () => {
  let titleErased: object | null = null;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  get.mockImplementation((path: string) => Promise.resolve(path.startsWith("/api/threads/") ? answer({ canErase: true, titleErased }) : { agents: [] }));
  post.mockImplementation(() => { titleErased = { by: "Jo", at: "2026-12-25T11:00:00Z" }; void client.invalidateQueries(); return new Promise(() => {}); }); // the answer never comes
  render(<QueryClientProvider client={client}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Actions for the title Paper" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Erase this title…" }));
  fireEvent.click(screen.getByRole("button", { name: "Erase for good" }));
  await vi.waitFor(() => expect(screen.getByRole("heading", { name: "Title erased" })).toHaveFocus());
});

const menus = async (more: object, erased: object | null) => {
  get.mockImplementation((path: string) => { const it = answer(more); return Promise.resolve(path.startsWith("/api/threads/") ? { ...it, messages: [{ ...it.messages[0], erased }, { ...it.messages[0], number: 2, author: lead }] } : { agents: [] }); });
  const page = wrap(<Messages id="th_1" slug="acme" archived={false} />);
  await screen.findByRole("list", { name: "Messages" });
  const names = screen.queryAllByRole("button", { name: /^Actions for/ }).map((x) => x.getAttribute("aria-label"));
  page.unmount();
  return names;
};

it("shows the menu with erasing only to who may erase", async () => {
  expect(await menus({ canErase: true }, null)).toEqual(["Actions for the title Paper", "Actions for message 1 of Jo", "Actions for message 2 of Press lead"]);
  expect(await menus({ canErase: false }, null)).toEqual([]);
});

it("shows no menu at a message or a title that is erased already", async () => {
  const erased = { by: "Jo", at: "2026-12-25T11:00:00Z" };
  expect(await menus({ canErase: true, canClose: true, titleErased: erased, title: "" }, erased)).toEqual(["Actions for message 2 of Press lead"]);
});

it("keeps no text of a thread in memory for who left the page", async () => {
  get.mockImplementation((path: string) => Promise.resolve(path.startsWith("/api/threads/") ? answer({}) : { agents: [] }));
  const client = new QueryClient();
  const page = render(<QueryClientProvider client={client}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
  await screen.findByText("Is it there?");
  page.unmount();
  await vi.waitFor(() => expect(JSON.stringify(client.getQueryCache().getAll().map((q) => q.state.data ?? null))).not.toContain("Is it there?"));
});

it("marks everything as read only when somebody presses the button", async () => {
  get.mockImplementation((path: string) => { const it = answer({ unread: 1, readTo: 0 }); return Promise.resolve(path.startsWith("/api/threads/") ? { ...it, messages: [{ ...it.messages[0], author: lead }] } : { agents: [] }); });
  wrap(<Messages id="th_1" slug="acme" archived={false} />);
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({ top: 9000, bottom: 9100 } as DOMRect); // nothing on the screen
  post.mockResolvedValue(undefined);
  fireEvent.click(await screen.findByRole("button", { name: "Mark all as read" }));
  await vi.waitFor(() => expect(post.mock.calls).toEqual([["/api/threads/th_1/read", { readFrom: 1, readTo: 1 }]]));
});

it("searches when the typing stops, and one at a time", async () => {
  const thread = answer({}).thread;
  get.mockResolvedValue({ threads: [thread], nextCursor: null, outside: false });
  const ends: ((v: object) => void)[] = [];
  post.mockImplementation(() => new Promise((ok) => { ends.push(ok); }));
  wrap(<ThreadsPage />);
  const field = await screen.findByRole("searchbox", { name: "Search threads" });
  const type = (value: string) => fireEvent.change(field, { target: { value } });
  vi.useFakeTimers();
  try {
    type("pa");
    type("pap");
    await act(async () => { await vi.advanceTimersByTimeAsync(450); });
    type("paper");
    await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
    expect(post.mock.calls).toEqual([["/api/threads/search", { words: "pap", project: "acme" }]]); // the first still runs
    await act(async () => { ends[0]?.({ threads: [], more: false, complete: true }); await vi.advanceTimersByTimeAsync(50); });
    expect(screen.queryByText("No threads found.")).toBeNull(); // that answer was about other words
    expect(post.mock.calls.slice(1)).toEqual([["/api/threads/search", { words: "paper", project: "acme" }]]);
    await act(async () => { ends[1]?.({ threads: [{ ...thread, found: { number: 1, spoken: "The paper came.", outside: false } }], more: false, complete: false }); await vi.advanceTimersByTimeAsync(50); });
    const said = screen.getByText("Not everything was searched: there is too much text."); // above what was found, where everybody sees it
    expect(said.compareDocumentPosition(screen.getByText("The paper came."))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  } finally { vi.useRealTimers(); }
});

it("shows the tickets a message names; a key without an answer stays the typed text", async () => {
  const asked: string[] = [];
  const says = (spoken: string, more: object = {}) => ({ number: 1, author: jo, outside: false, spoken, longer: "", createdAt: "2026-12-25T10:00:00Z", ...more });
  const messages = [says("AP-214 waits, AP-214 again, see https://x.example/AP-7. AP-999 and AP-998 too.", { longer: "And AP-3." }), says("", { number: 2, erased: { by: jo, at: "2026-12-25T10:00:00Z" } })];
  get.mockImplementation((path: string) => {
    if (path.startsWith("/api/threads/")) return Promise.resolve({ ...answer({ messages: 2 }), messages });
    if (path.startsWith("/api/tickets/lookup")) {
      asked.push(...decodeURIComponent(path.split("keys=")[1]).split(","));
      const known = [["AP-214", "Remove the old upload page", "review"], ["AP-3", "Print it", "done"]];
      return Promise.resolve({ tickets: known.filter(([key]) => asked.includes(key)).map(([key, title, status]) => ({ key, title, status, resolution: null, priority: "normal", archived: false })) });
    }
    return Promise.resolve(path.startsWith("/api/projects") ? { projects: [{ key: "AP", slug: "acme" }] } : { agents: [] });
  });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
  const chip = await screen.findByTestId("ticket-key-chip"); // one, though the message names it twice
  expect(chip).toHaveAccessibleName("AP-214, Remove the old upload page, Review");
  expect(chip).toHaveAttribute("href", "/t/AP-214");
  const text = document.querySelector(".thread-text")!;
  await vi.waitFor(() => expect(text.querySelectorAll("a[data-link=ticket]")).toHaveLength(2));
  expect(text.textContent).toContain("AP-999 and AP-998 too.");
  expect(asked).not.toContain("AP-7"); // part of an address
  fireEvent.click(screen.getByRole("button", { name: "Details" }));
  await vi.waitFor(() => expect(screen.getAllByTestId("ticket-key-chip").map((x) => x.getAttribute("href"))).toEqual(["/t/AP-214", "/t/AP-3"]));
});

/* A thread of 80 messages that each name AP-1; the lookup answers when `answers` does. */
const long = (answers: Promise<unknown>) => {
  const messages = Array.from({ length: 80 }, (_, i) => ({ number: i + 1, author: lead, outside: false, spoken: `Number ${i + 1} for AP-1`, longer: "", createdAt: "2026-12-25T10:00:00Z" }));
  get.mockImplementation(async (path: string) => {
    if (path.startsWith("/api/threads/")) return { ...answer({ messages: 80, readTo: 80, lastAuthor: lead }), messages: path.includes("after=0") ? messages.slice(0, 30) : messages.slice(30) };
    if (path.startsWith("/api/tickets/lookup")) { await answers; return { tickets: [{ key: "AP-1", title: "Print it", status: "done", resolution: null, priority: "normal", archived: false }] }; }
    return path.startsWith("/api/projects") ? { projects: [{ key: "AP", slug: "acme" }] } : { agents: [] };
  });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
};

it("draws a message with its tickets at once, so that they push nothing away later", async () => {
  let release = () => {}, first = -1; // how many cards there were when the messages came
  const seen = new MutationObserver(() => { if (first < 0 && document.querySelector("[data-number]")) first = document.querySelectorAll("[data-testid=ticket-key-chip]").length; });
  seen.observe(document.body, { childList: true, subtree: true });
  long(new Promise<void>((r) => { release = r; }));
  await vi.waitFor(() => expect(get.mock.calls.some(([path]) => String(path).startsWith("/api/tickets/lookup"))).toBe(true));
  expect(screen.queryByText(/Number 80/)).toBeNull();
  release();
  await screen.findByText(/Number 80/);
  seen.disconnect();
  expect(first).toBe(50);
});

it("shows the messages without their tickets when the lookup fails", async () => {
  const failed = Promise.reject(new ApiError(0, "network", "no answer"));
  failed.catch(() => undefined);
  long(failed);
  expect(await screen.findByText(/Number 80/)).toBeInTheDocument();
  expect(screen.queryByTestId("ticket-key-chip")).toBeNull();
});

it("leaves the reader at the same message when earlier ones come above it", async () => {
  let up = 0;
  vi.spyOn(window, "scrollY", "get").mockImplementation(() => up);
  vi.spyOn(window, "scrollBy").mockImplementation(((_x: number, y: number) => { up += y; }) as typeof window.scrollBy);
  const top = (x: Element) => [...document.querySelectorAll("[data-number]")].indexOf(x) * 100 - up;
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) { return { top: top(this), bottom: top(this) + 100 } as DOMRect; });
  post.mockResolvedValue(undefined);
  long(Promise.resolve());
  await screen.findByText(/Number 80/);
  up = 40;
  fireEvent.click(screen.getByRole("button", { name: "Show earlier messages" }));
  await screen.findByText(/Number 1 for/);
  expect(top(document.querySelector("[data-number='31']")!)).toBe(-40);
});

it("shows a message that was just sent without waiting for a slow lookup of its ticket", async () => {
  let sent = false;
  const one = answer({}), more = { number: 2, author: jo, outside: false, spoken: "See AP-5", longer: "", createdAt: "2026-12-25T10:01:00Z" };
  get.mockImplementation((path: string) => {
    if (path.startsWith("/api/threads/")) return Promise.resolve(sent ? { ...one, thread: { ...one.thread, messages: 2 }, messages: [...one.messages, more] } : one);
    if (path.startsWith("/api/tickets/lookup")) return new Promise(() => {}); // it never answers
    return Promise.resolve(path.startsWith("/api/projects") ? { projects: [{ key: "AP", slug: "acme" }] } : { agents: [] });
  });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={false} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
  fireEvent.change(await screen.findByRole("textbox", { name: "Message" }), { target: { value: "See AP-5" } });
  post.mockImplementation(() => { sent = true; return Promise.resolve({}); });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  await vi.waitFor(() => expect(document.querySelector("[data-number='2']")).not.toBeNull(), { timeout: 900 });
});

it("takes over the browser's hold of the page only while earlier messages load, also when that fails", async () => {
  const hold = () => (document.documentElement.style as unknown as { overflowAnchor?: string }).overflowAnchor || "auto";
  long(Promise.resolve());
  await screen.findByText(/Number 80/);
  await vi.waitFor(() => expect(hold()).toBe("auto"));
  const usual = get.getMockImplementation()!;
  let fail = () => {};
  get.mockImplementation((path: string) => (path.includes("after=0") ? new Promise((_, no) => { fail = () => no(new ApiError(404, "not_found", "gone")); }) : usual(path)));
  fireEvent.click(screen.getByRole("button", { name: "Show earlier messages" }));
  await vi.waitFor(() => expect(hold()).toBe("none"));
  await act(async () => fail());
  await vi.waitFor(() => expect(hold()).toBe("auto"));
});

it("takes no height for the keyboard where nothing stands over the messages: an archived project has no field", async () => {
  vi.stubGlobal("ResizeObserver", class { told: () => void; constructor(told: () => void) { this.told = told; } observe() { this.told(); } disconnect() { /* nothing to stop */ } });
  const size = vi.spyOn(Element.prototype, "getBoundingClientRect").mockReturnValue({ height: 76, top: 0, bottom: 76 } as DOMRect);
  try {
    get.mockImplementation((path: string) => Promise.resolve(path.startsWith("/api/threads/") ? answer({}) : { agents: [] }));
    const height = async (archived: boolean) => {
      const page = render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={archived} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
      const list = await screen.findByRole("list", { name: "Messages" });
      const said = list.style.getPropertyValue("--thread-field");
      page.unmount();
      return said;
    };
    expect(await height(false)).toBe("76px");
    expect(await height(true)).toBe("");
  } finally { size.mockRestore(); vi.unstubAllGlobals(); }
});

it("lifts links and buttons for the keyboard in a thread only, not in the comments of a ticket", async () => {
  const { readFileSync } = await vi.importActual<{ readFileSync: (path: string, how: "utf8") => string }>("node:fs"); // an import of the file is empty in a test
  const css = readFileSync("src/components/threads/threads.css", "utf8");
  const rules = [...css.replace(/\/\*[^]*?\*\//g, "").matchAll(/([^{}]+)\{[^{}]*--thread-field[^{}]*\}/g)].map((x) => x[1]!.trim());
  expect(rules).toHaveLength(1);
  expect(rules[0]).toMatch(/:focus-visible$/); // a click on a button low in the window would move the page
  const rule = rules[0]!.replace(/:focus-visible$/, "");
  document.body.innerHTML = '<div class="threads-column"><ol class="thread"><li><a id="in-thread" href="#x">x</a><button id="menu-row" class="menu-item">x</button></li></ol></div><ol class="thread"><li class="comment"><a id="in-comment" href="#x">x</a></li></ol>';
  expect(document.querySelector("#in-thread")!.matches(rule)).toBe(true);
  expect(document.querySelector("#menu-row")!.matches(rule)).toBe(false); // it takes the focus at a click too
  expect(document.querySelector("#in-comment")!.matches(rule)).toBe(false);
  document.body.innerHTML = "";
});

it("keeps what the keyboard reaches under the bars at the top, in a thread only, and leaves a click of the mouse alone", async () => {
  const { readFileSync } = await vi.importActual<{ readFileSync: (path: string, how: "utf8") => string }>("node:fs");
  const css = readFileSync("src/components/threads/threads.css", "utf8");
  const rules = [...css.replace(/\/\*[^]*?\*\//g, "").matchAll(/([^{}]+)\{\s*scroll-margin-top:[^{}]*\}/g)].map((x) => x[1]!.trim()).filter((x) => x.includes(":is(a, button)"));
  expect(rules).toHaveLength(1);
  expect(rules[0]).toMatch(/:focus-visible$/); // without it a click on a menu high in the window moves the page
  const where = rules[0]!.replace(/:focus-visible$/, "");
  document.body.innerHTML = '<div class="threads-column"><ol class="thread"><li><a id="in-thread" href="#x">x</a></li></ol></div><ol class="thread"><li class="comment"><a id="in-comment" href="#x">x</a></li></ol>';
  expect(document.querySelector("#in-thread")!.matches(where)).toBe(true);
  expect(document.querySelector("#in-comment")!.matches(where)).toBe(false);
  document.body.innerHTML = "";
});

it.each([false, true])("marks what was on the screen as read, in an archived project too (archived: %s)", async (archived) => {
  const ann = { id: "pp_ann", kind: "person", displayName: "Ann" };
  const one = answer({ unread: 1, readTo: 0, author: ann, lastAuthor: ann });
  const size = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) { const top = this.matches(".thread-foot") ? 600 : 100; return { top, bottom: top + 100, height: 100 } as DOMRect; });
  try {
    get.mockImplementation((path: string) => Promise.resolve(path.startsWith("/api/threads/") ? { ...one, messages: one.messages.map((x) => ({ ...x, author: ann })) } : { agents: [] }));
    post.mockResolvedValue({});
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><ToastProvider><MemoryRouter><BuiltinContext.Provider value="threads"><Messages id="th_1" slug="acme" archived={archived} /></BuiltinContext.Provider></MemoryRouter></ToastProvider></QueryClientProvider>);
    await vi.waitFor(() => expect(post).toHaveBeenCalledWith("/api/threads/th_1/read", { readFrom: 1, readTo: 1 }), { timeout: 900 });
  } finally { size.mockRestore(); }
});
