/* CL-453 step 2: the notifier inside the desktop app. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Envelope } from "../api/types";
import { APP_CALLBACK, resetAppBridgeForTest } from "./appBridge";
import { chooseEnv, createNotifier, desktopEnv, setDeviceSwitch, type NotifierEnv } from "./notifier";

const sent: string[] = [];
const N = "0123456789abcdef".repeat(2);
const tell = (notifications: string) => (window as unknown as Record<string, (...a: unknown[]) => void>)[APP_CALLBACK]("state", notifications, N);
const event = (over: Partial<Envelope> = {}): Envelope =>
  ({ seq: 1, type: "comment.created", notify: "mention", ticket: { key: "CL-9", title: "A title" }, payload: {}, ...over }) as unknown as Envelope;

beforeEach(() => {
  vi.useFakeTimers();
  sent.length = 0;
  localStorage.clear();
  resetAppBridgeForTest((url) => sent.push(url));
});
afterEach(() => vi.useRealTimers());

it("the app's environment wants notifications only when macOS allows them and this window has them on", () => {
  const env = desktopEnv(() => undefined);
  expect(env.enabled()).toBe(false); // not told yet
  tell("not_asked");
  expect(env.enabled()).toBe(false);
  tell("denied");
  expect(env.enabled()).toBe(false);
  tell("unavailable");
  expect(env.enabled()).toBe(false);
  tell("authorized");
  expect(env.enabled()).toBe(true);
  tell("provisional");
  expect(env.enabled()).toBe(true);
  setDeviceSwitch(false);
  expect(env.enabled()).toBe(false);
  setDeviceSwitch(true);
  expect(env.enabled()).toBe(true);
});

it("an event the server marked becomes a request to the app with its kind and tag, once the window is in the background", () => {
  tell("authorized");
  const notifier = createNotifier({ ...desktopEnv(() => undefined), background: () => true });
  notifier.handle(event());
  vi.advanceTimersByTime(10);
  expect(sent).toEqual([`crewhub-app:notify?k=mention&t=CL-9&n=${N}`]);
  const foreground = createNotifier({ ...desktopEnv(() => undefined), background: () => false });
  foreground.handle(event({ seq: 2 }));
  vi.advanceTimersByTime(1000);
  expect(sent).toHaveLength(1);
});

it("sends both owner notices to the desktop app without a ticket or any page text", () => {
  tell("authorized");
  const notifier = createNotifier({ ...desktopEnv(() => undefined), background: () => true });
  notifier.handle(event({ type: "restriction.updated", notify: "access_restriction", ticket: null, payload: { principalId: "person", event: "set" } }));
  notifier.handle(event({ seq: 2, type: "lane.alert", notify: "coordinator_blocked", ticket: null, payload: { id: "lv_0123456789AB", name: "sample" } }));
  vi.runAllTimers();
  expect(sent).toEqual([
    `crewhub-app:notify?k=access_restriction&t=restriction-1&n=${N}`,
    `crewhub-app:notify?k=coordinator_blocked&t=lv_0123456789AB&n=${N}`,
  ]);
});

it("the choice is made per call: the browser until the app announces itself, the app after", () => {
  const calls: string[] = [];
  const stub = (name: string): NotifierEnv => ({
    enabled: () => (calls.push(`${name}.enabled`), true),
    background: () => true,
    shouldShow: () => true,
    show: () => void calls.push(`${name}.show`),
    setUnread: () => undefined,
    label: () => name,
    open: () => undefined,
  });
  let inside = false;
  const env = chooseEnv(stub("browser"), stub("app"), () => inside);
  env.enabled();
  env.show({ title: "t", body: "b", tag: "CL-1", onClick: () => undefined });
  inside = true;
  env.enabled();
  env.show({ title: "t", body: "b", tag: "CL-1", onClick: () => undefined });
  expect(calls).toEqual(["browser.enabled", "browser.show", "app.enabled", "app.show"]);
});
