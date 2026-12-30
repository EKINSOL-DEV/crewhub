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

it("an admin's notice that a plugin was left out names the plugin and opens the plugins screen (CL-915)", () => {
  const shown: { title: string; body: string }[] = [];
  let opened = 0;
  const notifier = createNotifier({
    enabled: () => true,
    background: () => true,
    shouldShow: () => true,
    show: ({ title, body, onClick }) => {
      shown.push({ title, body });
      onClick();
    },
    setUnread: () => undefined,
    label: () => "Not running",
    open: () => undefined,
    openPlugins: () => void (opened += 1),
  });
  const leftOut = { type: "plugin.left_out", notify: "plugin_left_out", ticket: null, payload: { pluginId: "deploy", version: "1.0.0", reason: "reserved_id" } } as Partial<Envelope>;
  notifier.handle(event(leftOut));
  notifier.handle(event(leftOut)); // the same event again (a reconnect) says nothing
  expect(shown).toEqual([{ title: "deploy", body: "Not running" }]);
  expect(opened).toBe(1);
});

test("an Intake notice shows the number and what happened, and opens its page", () => {
  const shown: string[][] = [];
  const opened: (string | null)[][] = [];
  const notifier = createNotifier({
    enabled: () => true, background: () => true, shouldShow: () => true, setUnread: () => undefined, label: () => "", open: () => undefined,
    show: ({ title, body, onClick }) => {
      shown.push([title, body]);
      onClick();
    },
    openIntake: (slug, page) => void opened.push([slug, page]),
  });
  const notice = (seq: number, what: string, key: string | null) => event({
    seq, type: "intake.notice", notify: "intake", ticket: null, project: { slug: "alpha", key: "AL" }, actor: { id: "adam", kind: "user" }, payload: { recipientId: "nick", what, key },
  } as Partial<Envelope>);
  notifier.handle(notice(501, "request", "AL-5"));
  notifier.handle(notice(502, "policy_published", null));
  notifier.handle(notice(503, "unknown", "AL-5"));
  notifier.handle(notice(504, "correction_erased", "AL-5"));
  expect(shown).toEqual([["AL-5", "New request"], ["AL", "New guardrails, published by adam"],
    ["AL-5", "An admin erased request AL-5, so the proposed change of its classes no longer counts. Nothing to decide any more"]]);
  expect(opened).toEqual([["alpha", "inbox"], ["alpha", "policies"], ["alpha", null]]);
});
