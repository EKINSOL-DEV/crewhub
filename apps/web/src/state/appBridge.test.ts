/* CL-453 step 2: the page's side of bridge A. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { APP_CALLBACK, appState, askApp, inApp, notifyApp, resetAppBridgeForTest, subscribeApp } from "./appBridge";
import type { NotifyType } from "../api/types";

const N = "0123456789abcdef".repeat(2);
const sent: string[] = [];
const app = (...args: unknown[]) => (window as unknown as Record<string, (...a: unknown[]) => void>)[APP_CALLBACK](...args);
const say = (state: string) => app("state", state, N);
const run = (ms: number) => vi.advanceTimersByTime(ms);

beforeEach(() => {
  vi.useFakeTimers();
  sent.length = 0;
  resetAppBridgeForTest((url) => sent.push(url));
});
afterEach(() => vi.useRealTimers());

it("outside the app nothing is sent and nothing is asked", () => {
  expect(inApp()).toBe(false);
  expect(askApp("state")).toBe(false);
  expect(notifyApp("mention", "CL-1", () => undefined)).toBe(false);
  run(1000);
  expect(sent).toEqual([]);
});

it("the app calls ONE private callback, defined once and frozen: no event is dispatched and a listener sees nothing", () => {
  const descriptor = Object.getOwnPropertyDescriptor(window, APP_CALLBACK);
  expect(descriptor).toMatchObject({ enumerable: false, writable: false, configurable: false });
  expect(Object.isFrozen(descriptor?.value)).toBe(true);
  expect(() => Object.defineProperty(window, APP_CALLBACK, { value: () => undefined })).toThrow();
  expect(Object.keys(window)).not.toContain(APP_CALLBACK);
  const heard = vi.fn();
  window.addEventListener("crewhub-app", heard);
  say("authorized");
  window.removeEventListener("crewhub-app", heard);
  expect(heard).not.toHaveBeenCalled();
  expect(inApp()).toBe(true);
});

it("a forged browser activation does not work: an event dispatched on window is ignored, and the callback takes only the five fixed words and a well-formed nonce", () => {
  window.dispatchEvent(new CustomEvent("crewhub-app", { detail: { notifications: "authorized", nonce: "0".repeat(32) } }));
  expect(inApp()).toBe(false);
  const seen = vi.fn();
  const stop = subscribeApp(seen);
  say("granted");
  say("authorized'});alert(1);//");
  app("state", "authorized", "");
  app("state", "authorized", "x'});alert(1);//");
  app("state", "authorized", N.toUpperCase());
  app("state", 5, N);
  app(null, "authorized", N);
  app("other", "authorized", N);
  expect(inApp()).toBe(false);
  say("not_asked");
  expect(inApp()).toBe(true);
  expect(appState()).toBe("not_asked");
  say("denied");
  expect(appState()).toBe("denied");
  expect(seen).toHaveBeenCalledTimes(2);
  stop();
  say("authorized");
  expect(seen).toHaveBeenCalledTimes(2);
});

it("a request is the reserved link with the nonce, one at a time with a gap, so two in a tick do not replace each other", () => {
  say("authorized");
  expect(askApp("ask")).toBe(true);
  expect(notifyApp("new_ticket", "CL-453", () => undefined)).toBe(true);
  expect(notifyApp("agent_action_expired", "aa_0123456789AB", () => undefined)).toBe(true);
  expect(sent).toEqual([`crewhub-app:ask?n=${N}`]);
  run(150);
  expect(sent).toEqual([`crewhub-app:ask?n=${N}`, `crewhub-app:notify?k=new_ticket&t=CL-453&n=${N}`]);
  run(150);
  expect(sent).toEqual([`crewhub-app:ask?n=${N}`, `crewhub-app:notify?k=new_ticket&t=CL-453&n=${N}`, `crewhub-app:notify?k=agent_action_expired&t=aa_0123456789AB&n=${N}`]);
  run(1000);
  expect(sent).toHaveLength(3);
});

it("a kind that is not on the closed list, or a tag the app would refuse, is not sent, and nothing in a value can add a parameter", () => {
  say("authorized");
  for (const kind of ["mention&extra=value", "other", "", "Mention", "mention#x"]) expect(notifyApp(kind as NotifyType, "CL-1", () => undefined)).toBe(false);
  for (const tag of ["", "a b", "a/b", "a'b", "é", "x".repeat(41), "CL-1&n=0", "CL-1#x"]) expect(notifyApp("mention", tag, () => undefined)).toBe(false);
  run(2000);
  expect(sent).toEqual([]);
  expect(notifyApp("mention", "CL-1", () => undefined)).toBe(true);
  expect(sent).toEqual([`crewhub-app:notify?k=mention&t=CL-1&n=${N}`]);
});

it("the queue is bounded: a burst keeps the newest 20 notifications, drops the oldest with one counted line, and never drops a state, ask or test request", () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  say("authorized");
  expect(askApp("state")).toBe(true); // goes out at once and starts the pump
  for (let i = 0; i < 100; i += 1) expect(notifyApp("new_ticket", `CL-${i}`, () => undefined)).toBe(true);
  expect(askApp("ask")).toBe(true);
  expect(askApp("test")).toBe(true);
  expect(askApp("ask")).toBe(true); // a second ask replaces the waiting one: one of each waits
  run(10_000);
  const notifies = sent.filter((u) => u.startsWith("crewhub-app:notify"));
  expect(notifies).toHaveLength(20);
  expect(notifies[0]).toContain("t=CL-80&");
  expect(notifies[19]).toContain("t=CL-99&");
  expect(sent.filter((u) => u.startsWith("crewhub-app:ask"))).toHaveLength(1);
  expect(sent.filter((u) => u.startsWith("crewhub-app:test"))).toHaveLength(1);
  expect(sent.filter((u) => u.startsWith("crewhub-app:state"))).toHaveLength(1);
  expect(warn).toHaveBeenCalledTimes(1);
  expect(warn.mock.calls[0][0]).toContain("80 notification request(s)");
  warn.mockRestore();
});

it("a notification for a tag that is already waiting replaces it", () => {
  say("authorized");
  askApp("state"); // starts the pump so the next requests wait
  notifyApp("mention", "CL-5", () => undefined);
  notifyApp("status_mine", "CL-5", () => undefined);
  run(1000);
  expect(sent.filter((u) => u.startsWith("crewhub-app:notify"))).toEqual([`crewhub-app:notify?k=status_mine&t=CL-5&n=${N}`]);
});

it("a click handler is kept until its notification is clicked or an hour has passed, not by count", () => {
  say("authorized");
  const handlers = Array.from({ length: 300 }, () => vi.fn());
  handlers.forEach((handler, i) => notifyApp("mention", `CL-${i}`, handler));
  run(120_000);
  app("click", "mention", "CL-0");
  app("click", "mention", "CL-0");
  app("click", "mention", "CL-299");
  expect(handlers[0]).toHaveBeenCalledTimes(1);
  expect(handlers[299]).toHaveBeenCalledTimes(1);
  expect(handlers[100]).not.toHaveBeenCalled();
  app("click", "mention", "CL-100");
  expect(handlers[100]).toHaveBeenCalledTimes(1);
  // an hour later the unanswered ones are gone, and a newer one still works
  const late = vi.fn();
  run(61 * 60 * 1000);
  notifyApp("mention", "CL-400", late);
  app("click", "mention", "CL-1");
  expect(handlers[1]).not.toHaveBeenCalled();
  app("click", "mention", "CL-400");
  expect(late).toHaveBeenCalledTimes(1);
  // a click with an unknown kind or a bad tag runs nothing
  app("click", "nothing", "CL-400");
  app("click", "mention", "a'b");
});

it("a click on a handler that has expired runs nothing, even though it was never replaced", () => {
  say("authorized");
  const open = vi.fn();
  notifyApp("mention", "CL-3", open);
  run(61 * 60 * 1000); // nothing else was registered meanwhile, so no registration swept it
  app("click", "mention", "CL-3");
  expect(open).not.toHaveBeenCalled();
  const fresh = vi.fn();
  notifyApp("mention", "CL-4", fresh);
  run(59 * 60 * 1000);
  app("click", "mention", "CL-4");
  expect(fresh).toHaveBeenCalledTimes(1);
});

it("at the ceiling a new registration is refused with one counted line and no live handler is dropped", () => {
  const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
  say("authorized");
  const live = Array.from({ length: 2000 }, () => vi.fn());
  live.forEach((handler, i) => expect(notifyApp("mention", `T${i}`, handler)).toBe(true));
  run(60 * 1000); // the queue drains (it keeps the newest 20 requests; the handlers are all kept)
  expect(notifyApp("mention", "NEW1", () => undefined)).toBe(false);
  expect(notifyApp("mention", "NEW2", () => undefined)).toBe(false);
  run(1000);
  const lines = warn.mock.calls.map((call) => String(call[0])).filter((line) => line.includes("were not made"));
  expect(lines).toHaveLength(1);
  expect(lines[0]).toContain("2 notification(s)");
  app("click", "mention", "T0");
  app("click", "mention", "T1999");
  expect(live[0]).toHaveBeenCalledTimes(1);
  expect(live[1999]).toHaveBeenCalledTimes(1);
  // a tag that is already registered may be registered again (it replaces its own handler)
  expect(notifyApp("mention", "T5", () => undefined)).toBe(true);
  warn.mockRestore();
});
