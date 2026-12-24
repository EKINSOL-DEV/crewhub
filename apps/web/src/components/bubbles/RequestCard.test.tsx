/* CL-947: a request that the server refuses to confirm says why, and only Decline is left. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
const post = vi.hoisted(() => vi.fn(async () => ({})));
vi.mock("../../api/client", async (orig) => { const real = await orig<typeof import("../../api/client")>(); return { ...real, api: { ...real.api, post } }; });
import { ApiError } from "../../api/client";
import type { PendingRequest } from "../../api/types";
import { RequestCard } from "./RequestCard";

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); post.mockClear(); });
const request: PendingRequest = { id: "r1", messageId: "m1", agent: "lead", agentName: "Lead", action: "repos.patch", target: "alpha", expiresAt: "", text: "", facts: [{ name: "To", value: "release" }], onlyDecline: null };
/** A card that came up rests a moment; these tests look after that. */
const rests = () => act(() => { vi.advanceTimersByTime(1000); });
const show = (over: Partial<PendingRequest>) => { render(<QueryClientProvider client={new QueryClient()}><RequestCard request={{ ...request, ...over }} /></QueryClientProvider>); rests(); };
const drawn = () => act(() => { vi.advanceTimersByTime(50); });
const tap = (el: Element) => { fireEvent.click(el); drawn(); };
const scrolled = (el: Element | Document) => { fireEvent.scroll(el); drawn(); };
const off = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name }).disabled;

it.each([["no_lines", /does not say what will change/], ["unclear", /cannot show the new name exactly/], ["changed", /is not what this card says any more/]] as const)("%s: only Decline is left", (onlyDecline, why) => {
  show({ onlyDecline, facts: onlyDecline === "no_lines" ? null : request.facts });
  expect(screen.getByText(why)).toBeTruthy();
  expect([off("Confirm"), off("Decline")]).toEqual([true, false]);
});

it("a card that is still true can be confirmed", () => {
  show({});
  expect(screen.getByText("release")).toBeTruthy();
  expect(off("Confirm")).toBe(false);
});

it("an action without words says so itself, and never shows its internal name", () => {
  show({ action: "some.action", facts: null });
  expect(screen.getByText(/does not say what will change/)).toBeTruthy();
  expect(document.body.textContent).not.toContain("some.action");
});

it("a text that was cut short can be opened", () => {
  show({ facts: [{ name: "Description", value: "One...", full: "One\ntwo" }] });
  fireEvent.click(screen.getByRole("button", { name: "Show all of it: Description" }));
  expect(document.querySelector(".request-whole")?.textContent).toBe("One\ntwo");
});

/* A box of 100 (or `high`) high that scrolls, with `above` before the card, its text `tall` high, and buttons of 20 that stick to the bottom of the box when the card is pinned. */
function inBox(tall: () => number, { above = 0, high = 100, pinned = true, start = 0, first = {} as Partial<PendingRequest> } = {}) {
  const box = () => document.querySelector<HTMLElement>("[data-testid=box]")!;
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(100);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(20);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.dataset.testid === "box") return new DOMRect(0, 0, 10, high);
    const top = above - box().scrollTop, last = top + tall();
    if (this.className === "notice-actions") return new DOMRect(0, pinned ? Math.min(80, last) : last, 10, 20);
    return new DOMRect(0, this.className === "notice-text" ? top : last, 10, 0);
  });
  const client = new QueryClient();
  const page = (over: Partial<PendingRequest> | null) => <QueryClientProvider client={client}><div data-testid="box" style={{ overflowY: "auto" }}>{over ? <RequestCard key={over.id ?? "r1"} request={{ ...request, ...over }} pinned={pinned} /> : null}</div></QueryClientProvider>;
  const view = render(page(null));
  box().scrollTop = start;
  const becomes = (over: Partial<PendingRequest> | null) => view.rerender(page(over));
  becomes(first);
  rests();
  return { scrollTo: (y: number) => { box().scrollTop = y; scrolled(box()); }, becomes, box };
}
const sentence = () => screen.queryByText("Read to the end first");
const press = (box: HTMLElement) => { tap(sentence()!); scrolled(box); };

it("a card that fits is ready without a sentence", () => {
  inBox(() => 60);
  expect([off("Confirm"), sentence()]).toEqual([false, null]);
});

it("a taller card: Confirm waits for the whole text, Decline does not", () => {
  const { scrollTo } = inBox(() => 200);
  expect([off("Confirm"), off("Decline")]).toEqual([true, false]);
  scrollTo(60);
  expect(off("Confirm")).toBe(true);
  scrollTo(120);
  expect(off("Confirm")).toBe(false);
  scrollTo(0);
  expect(off("Confirm")).toBe(false);
});

it("lines that were jumped over were not seen; the sentence goes back to the first of them", () => {
  const { scrollTo, box } = inBox(() => 400);
  scrollTo(320);
  expect(off("Confirm")).toBe(true);
  press(box());
  expect(box().scrollTop).toBe(56);
});

it("a second click before the screen was drawn again reads nothing", () => {
  const { box } = inBox(() => 200);
  for (let i = 0; i < 6; i++) { fireEvent.click(sentence()!); fireEvent.scroll(box()); }
  expect(off("Confirm")).toBe(true);
});

it("the sentence comes to the end in a very low box too", () => {
  const { box } = inBox(() => 400, { high: 24, pinned: false });
  for (let i = 0; i < 80 && off("Confirm"); i++) press(box());
  expect(off("Confirm")).toBe(false);
});

it("the sentence goes one screen further and never confirms; its place and the focus stay in the card", () => {
  const { box } = inBox(() => 200);
  const button = sentence()!;
  button.focus();
  for (let i = 0; i < 4 && off("Confirm"); i++) press(box());
  expect(off("Confirm")).toBe(false);
  expect(sentence()).toBe(button);
  expect(document.activeElement?.className).toBe("notice-text");
  expect(screen.getByRole("status")).toHaveTextContent("You have read to the end");
});

it("another text is read from its first line again, also when nobody scrolled", () => {
  const { scrollTo, becomes, box } = inBox(() => 200);
  scrollTo(60); scrollTo(120);
  expect(off("Confirm")).toBe(false);
  becomes({ facts: [{ name: "To", value: "main" }] });
  expect([off("Confirm"), box().scrollTop]).toEqual([true, 0]);
});

it("the next request in the same place starts at its first line", () => {
  const { scrollTo, becomes, box } = inBox(() => 200);
  scrollTo(60); scrollTo(120);
  becomes({ id: "r2" });
  expect([off("Confirm"), box().scrollTop]).toEqual([true, 0]);
});

it("a card that comes up where nothing was rests a moment too, so that the second click of a double click does not confirm it", () => {
  const { becomes } = inBox(() => 60);
  becomes(null);
  rests();
  becomes({ id: "r2" });
  expect([off("Confirm"), off("Decline"), sentence()]).toEqual([true, false, null]);
  rests();
  expect(off("Confirm")).toBe(false);
});

it("a short card in the place of another rests a moment, so that a double click does not confirm it", () => {
  const { becomes } = inBox(() => 60);
  expect(off("Confirm")).toBe(false);
  becomes({ id: "r2" });
  expect([off("Confirm"), off("Decline"), sentence()]).toEqual([true, false, null]);
  act(() => { vi.advanceTimersByTime(900); });
  expect(off("Confirm")).toBe(true);
  act(() => { vi.advanceTimersByTime(200); });
  expect(off("Confirm")).toBe(false);
});

it.each([["another text in the same card", {}], ["another request", { id: "r2" }]])("a press that began before %s does not confirm, however long it lasts", async (_, over) => {
  const { becomes } = inBox(() => 60);
  fireEvent.pointerDown(screen.getByRole("button", { name: "Confirm" }));
  becomes({ ...over, facts: [{ name: "To", value: "main" }] });
  act(() => { vi.advanceTimersByTime(3000); });
  const confirm = screen.getByRole("button", { name: "Confirm" });
  expect(off("Confirm")).toBe(false);
  fireEvent.pointerUp(confirm); fireEvent.click(confirm);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(post).not.toHaveBeenCalled();
  fireEvent.pointerDown(confirm); fireEvent.pointerUp(confirm); fireEvent.click(confirm);
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(post).toHaveBeenCalledTimes(1);
});

it("a confirm that comes too late says so on the card, also before the list says it; then the list's own sentence stands alone", async () => {
  post.mockRejectedValueOnce(new ApiError(409, "request_outdated", "", null));
  const { becomes } = inBox(() => 60);
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  await act(() => vi.advanceTimersByTimeAsync(10));
  expect(screen.getByRole("alert")).toHaveTextContent("What is there now is not what the card says");
  becomes({ onlyDecline: "changed" });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText(/not what this card says any more/)).toBeTruthy();
});

it.each([["far above, while the chat stands at its bottom", 300, 200, 2420], ["a tall one of which only the end is in view", 300, 400, 620]])("in the conversation, a card %s, was not read", (_, above, tall, start) => {
  const { scrollTo } = inBox(() => tall, { above, start, pinned: false });
  expect(off("Confirm")).toBe(true);
  for (let y = above; y <= above + tall; y += 60) scrollTo(y);
  expect(off("Confirm")).toBe(false);
});

it("a text that was cut short is unread until it was open to its end; closing it before that does not help", () => {
  let tall = 60;
  const { scrollTo } = inBox(() => tall, { first: { facts: [{ name: "Description", value: "One...", full: "One\ntwo" }] } });
  expect(off("Confirm")).toBe(true);
  tall = 300;
  tap(screen.getByText("Show the cut lines first"));
  expect(document.querySelector(".request-whole")?.textContent).toBe("One\ntwo");
  tall = 60;
  fireEvent.click(screen.getByRole("button", { name: /Show less/ }));
  expect(off("Confirm")).toBe(true);
  tall = 300;
  tap(screen.getByRole("button", { name: /Show all of it/ }));
  for (const y of [70, 140, 210]) scrollTo(y);
  expect(off("Confirm")).toBe(true);
  scrollTo(220);
  expect(off("Confirm")).toBe(false);
});

it.each([["a scroll", (box: HTMLElement) => scrolled(box)], ["a click on the sentence", () => tap(sentence()!)]] as const)("when nothing can be measured, %s is enough", (_, person) => {
  const { box } = inBox(() => Number.NaN);
  expect(off("Confirm")).toBe(true);
  person(box());
  expect(off("Confirm")).toBe(false);
});

it("on a page, what lies behind the bars of the page is not read yet", () => {
  let y = 0;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.className === "topbar") return new DOMRect(0, 0, 10, 50);
    if (this.className === "menu-bar") return new DOMRect(0, window.innerHeight - 60, 10, 60);
    const top = 60 - y, last = top + window.innerHeight - 90; // the last line stands 30 high behind the bar at the bottom
    return new DOMRect(0, this.className === "notice-text" ? top : last, 10, this.className === "notice-actions" ? 20 : 0);
  });
  render(<QueryClientProvider client={new QueryClient()}><div className="topbar" /><RequestCard request={request} /><div className="menu-bar" /></QueryClientProvider>);
  rests();
  expect(off("Confirm")).toBe(true);
  y = 5;
  scrolled(document);
  expect(off("Confirm")).toBe(true);
  y = 40;
  scrolled(document);
  expect(off("Confirm")).toBe(false);
});

/* The buttons beside the text on a wide card, halfway its height; or under it. */
it.each([["beside", 200, true], ["beside", 1500, false], ["under", 200, true], ["under", 1500, false]] as const)("on a page, buttons %s a text %i high: ready at once %s, and always once the whole text was in view", (where, tall, atOnce) => {
  let y = 0;
  const scrollBy = vi.spyOn(window, "scrollBy").mockImplementation(() => {});
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    const top = 60 - y;
    if (this.className === "notice-actions") return where === "beside" ? new DOMRect(300, top + tall / 2, 100, 20) : new DOMRect(0, top + tall, 100, 20);
    return this.className === "notice-text" ? new DOMRect(0, top, 300, tall) : new DOMRect(0, top + tall, 0, 0);
  });
  show({});
  expect(off("Confirm")).toBe(!atOnce);
  if (atOnce) return;
  const to = (next: number) => { y = next; scrolled(document); };
  to(tall / 2 - window.innerHeight / 2); // the middle, where the buttons beside it are in view
  expect(off("Confirm")).toBe(true);
  tap(sentence()!);
  expect(scrollBy).toHaveBeenCalled();
  expect([off("Confirm"), post.mock.calls.length]).toEqual([true, 0]);
  to(tall + 60 - window.innerHeight);
  expect(off("Confirm")).toBe(false);
});

it.each(["beside", "under"] as const)("a card whose own inside has a scroll style too is read in the box around it, buttons %s the text", (where) => {
  let y = 0;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.dataset.testid === "box") return new DOMRect(0, 0, 400, 100);
    const top = 10 - y;
    if (this.className === "notice-actions") return where === "beside" ? new DOMRect(300, top + 100, 100, 20) : new DOMRect(0, top + 200, 100, 20);
    return this.tagName === "SPAN" ? new DOMRect(0, top + 200, 0, 0) : new DOMRect(0, top, 300, 200);
  });
  render(<QueryClientProvider client={new QueryClient()}><style>{".card-body { overflow-y: auto; }"}</style><div data-testid="box" style={{ overflowY: "auto" }}><RequestCard request={request} /></div></QueryClientProvider>);
  rests();
  expect(off("Confirm")).toBe(true);
  for (const [next, waits] of [[60, true], [110, false]] as const) {
    y = next;
    scrolled(screen.getByTestId("box"));
    expect(off("Confirm")).toBe(waits);
  }
});

/* Enlarged with two fingers: the window stays as it is, and the screen shows a part of it that moves without a scroll of the page. */
it("enlarged, only what is on the screen counts; when the lines run off it, the sentence says so and made smaller it works again", () => {
  const screenNow = Object.assign(new EventTarget(), { offsetTop: 0, offsetLeft: 0, width: 300, height: 100, scale: 1.2 });
  vi.stubGlobal("visualViewport", screenNow);
  const to = (now: Partial<typeof screenNow>, type = "scroll") => act(() => { Object.assign(screenNow, now); screenNow.dispatchEvent(new Event(type)); vi.advanceTimersByTime(50); });
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.className === "notice-actions") return new DOMRect(0, 250, 100, 20);
    return this.className === "notice-text" ? new DOMRect(10, 50, 280, 200) : new DOMRect(10, 250, 0, 0);
  });
  show({});
  expect(off("Confirm")).toBe(true);
  to({ offsetTop: 160 }); // the end, and the middle was skipped
  expect(off("Confirm")).toBe(true);
  to({ scale: 3, width: 120, height: 40 }, "resize");
  for (let y = 0; y <= 240; y += 20) to({ offsetTop: y });
  expect([off("Confirm"), sentence()]).toEqual([true, null]);
  fireEvent.click(screen.getByText("Zoom out to read all of it"));
  expect(off("Confirm")).toBe(true);
  to({ scale: 1.2, width: 300, height: 100, offsetTop: 0 }, "resize");
  expect(sentence()).toBeTruthy();
  for (const y of [80, 160]) to({ offsetTop: y });
  expect(off("Confirm")).toBe(false);
  vi.unstubAllGlobals();
});

/* A page can have bars of its own over the card, as the wizard for a new project has: the browser says what lies there. */
it("what any other bar lies over is not read yet; and it can be read once nothing lies there", () => {
  let y = 0, bars = { top: 100, bottom: 60 };
  const last = () => window.innerHeight - bars.bottom, tall = window.innerHeight;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.dataset.bar === "top") return new DOMRect(0, 0, 300, bars.top);
    if (this.dataset.bar === "bottom") return new DOMRect(0, last(), 300, bars.bottom);
    return new DOMRect(0, this.className === "notice-text" ? 90 - y : 90 - y + tall, 300, this.className === "notice-text" ? tall : 0);
  });
  Object.assign(document, { elementFromPoint: (_: number, at: number) => document.querySelector(at < bars.top ? "[data-in=top]" : at >= last() ? "[data-in=bottom]" : ".notice-text") });
  render(<QueryClientProvider client={new QueryClient()}><div data-bar="top" style={{ position: "sticky" }}><b data-in="top" /></div><RequestCard request={request} /><div data-bar="bottom" style={{ position: "sticky" }}><b data-in="bottom" /></div></QueryClientProvider>);
  const to = (next: number) => { y = next; scrolled(document); };
  rests();
  to(200); // the first lines never came out from behind the bar
  expect(off("Confirm")).toBe(true);
  bars = { top: 0, bottom: 0 };
  to(90);
  expect(off("Confirm")).toBe(false);
  Reflect.deleteProperty(document, "elementFromPoint");
});

it("enlarged, lines that run off on the left only do not count either", () => {
  vi.stubGlobal("visualViewport", Object.assign(new EventTarget(), { offsetTop: 0, offsetLeft: 60, width: 300, height: 700, scale: 1.2 }));
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) { return this.className === "notice-text" ? new DOMRect(10, 50, 280, 200) : new DOMRect(10, 250, 0, 0); });
  show({});
  expect(off("Confirm")).toBe(true);
  expect(screen.getByText("Zoom out to read all of it")).toBeTruthy();
  vi.unstubAllGlobals();
});

it.each([["at the right", 150, 300], ["between the left and the middle", 20, 140]])("a notice over the middle, %s, holds it up, and once it is gone the sentence is enough: nothing has to be scrolled", (_, left, right) => {
  let notice = true;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.dataset.notice) return new DOMRect(left, 200, right - left, 40);
    return this.className === "notice-text" ? new DOMRect(0, 90, 300, 300) : new DOMRect(0, 390, 0, 0);
  });
  Object.assign(document, { elementFromPoint: (x: number, y: number) => document.querySelector(notice && x >= left && x < right && y >= 200 && y < 240 ? "[data-notice]" : ".notice-text") });
  render(<QueryClientProvider client={new QueryClient()}><RequestCard request={request} /><div data-notice="1" style={{ position: "fixed" }} /></QueryClientProvider>);
  rests();
  scrolled(document);
  expect(off("Confirm")).toBe(true);
  notice = false;
  tap(sentence()!);
  expect(off("Confirm")).toBe(false);
  Reflect.deleteProperty(document, "elementFromPoint");
});

it("two bars in one layer over the whole window: only the bars lie over the text", () => {
  let y = 0;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.dataset.layer) return new DOMRect(0, 0, 300, window.innerHeight);
    if (this.dataset.bar) return new DOMRect(0, this.dataset.bar === "top" ? 0 : window.innerHeight - 50, 300, 50);
    return this.className === "notice-text" ? new DOMRect(0, 60 - y, 300, window.innerHeight) : new DOMRect(0, 60 - y + window.innerHeight, 0, 0);
  });
  Object.assign(document, { elementFromPoint: (_: number, at: number) => document.querySelector(at < 50 ? "[data-bar=top]" : at >= window.innerHeight - 50 ? "[data-bar=bottom]" : ".notice-text") });
  render(<QueryClientProvider client={new QueryClient()}><RequestCard request={request} /><div data-layer="1" style={{ position: "fixed", pointerEvents: "none" }}><div data-bar="top" style={{ pointerEvents: "auto" }} /><div data-bar="bottom" style={{ pointerEvents: "auto" }} /></div></QueryClientProvider>);
  rests();
  expect(off("Confirm")).toBe(true);
  y = 120;
  scrolled(document);
  expect(off("Confirm")).toBe(false);
  Reflect.deleteProperty(document, "elementFromPoint");
});

it("lines count once they are drawn: not when the card moved away before that", () => {
  let top = 0;
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) { return new DOMRect(0, this.className === "notice-text" ? top : top + 200, 300, this.className === "notice-text" ? 200 : 0); });
  render(<QueryClientProvider client={new QueryClient()}><RequestCard request={request} /></QueryClientProvider>);
  top = window.innerHeight - 50; // something above it came in, before the first frame
  rests();
  expect(off("Confirm")).toBe(true);
  top = 100;
  scrolled(document);
  expect(off("Confirm")).toBe(false);
});

it("a bar with a gap above it: the sentence puts the next line where it can be seen", () => {
  let y = 0;
  const bar = (at: number) => at >= 40 && at < 160;
  vi.spyOn(window, "scrollBy").mockImplementation(((_: number, by: number) => { y += by; }) as typeof window.scrollBy);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    if (this.dataset.bar) return new DOMRect(0, 40, 300, 120);
    return new DOMRect(0, this.className === "notice-text" ? 60 - y : 1560 - y, 300, this.className === "notice-text" ? 1500 : 0);
  });
  Object.assign(document, { elementFromPoint: (_: number, at: number) => document.querySelector(bar(at) ? "[data-bar]" : ".notice-text") });
  render(<QueryClientProvider client={new QueryClient()}><div data-bar="1" style={{ position: "fixed" }} /><RequestCard request={request} /></QueryClientProvider>);
  rests();
  for (let i = 0; i < 12 && off("Confirm"); i++) tap(sentence()!);
  expect(off("Confirm")).toBe(false);
  Reflect.deleteProperty(document, "elementFromPoint");
});

it.each([["in view only between two frames was never on the screen", false], ["in view from then on is read without a scroll", true]])("a card that comes %s", (_, stays) => {
  let top = 2000, came = false;
  vi.spyOn(window, "requestAnimationFrame").mockImplementation((frame) => window.setTimeout(() => { top = came && stays ? 0 : 2000; frame(0); top = 0; came = true; }, 16));
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) { return new DOMRect(0, this.className === "notice-text" ? top : top + 200, 300, this.className === "notice-text" ? 200 : 0); });
  show({});
  expect(off("Confirm")).toBe(!stays);
});
