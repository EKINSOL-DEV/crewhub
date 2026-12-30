/* CL-453 step 2 (bridge A): how this page talks to the desktop app WITHOUT a capability.

   The app tells the page by calling ONE private callback, `window.__crewhubApp(what, a, b)`, that this module defines once at load (non-enumerable, non-writable, non-configurable, frozen) and captures: `("state", word,
   nonce)` after each load of the engine's page and each answer, `("click", kind, tag)` when the person clicked a notification. No event is dispatched, so a listener registered by another script sees nothing, and the nonce lives
   only in this module's closure. That first call is also how the page knows it is inside the app window: a browser never gets it, so nothing here sends a request there.
   The page asks by navigating to a reserved link `crewhub-app:<verb>?<query>` that the app recognises, denies and answers (apps/desktop/src-tauri/src/apprequest.rs: four verbs, a fixed grammar); every request carries the
   nonce, which is how the app knows the request comes from the top document and not from a frame.
   THREAT LIMIT, said plainly: the callback's name is fixed (the app's `eval` must be able to call it), so a script running inside our own page can call it, forge a state, or read nothing back; such a script would already be a
   full compromise of the page, which can do everything the signed-in person can. Our CSP allows only our own bundle and the web app renders no frame, so the hardening here is against accident and against the cheap routes
   (a broadcast event any listener could read or fake), not against our own code turned hostile.
   Requests go out one at a time with a short gap (two navigations in one tick replace each other before the app sees the first), from a bounded queue: a notification for a tag that is already waiting replaces it, the
   oldest waiting notification is dropped (and counted) beyond MAX_PENDING_NOTIFY, a state, ask or test request is never dropped (and only one of each waits). */
import type { NotifyType } from "../api/types";

export type AppNotificationState = "unavailable" | "not_asked" | "authorized" | "provisional" | "denied";
const STATES: readonly string[] = ["unavailable", "not_asked", "authorized", "provisional", "denied"];
const KINDS = ["mention", "waiting_on_me", "new_ticket", "comment_on_mine", "status_mine", "agent_done_question", "watchdog", "coordinator_blocked", "agent_action_ambiguous", "agent_action_expired", "access_restriction", "plugin_left_out", "intake"] as const satisfies readonly NotifyType[];
type KindsCover = Exclude<NotifyType, (typeof KINDS)[number]> extends never ? true : never;
const kindsCoverEveryNotifyType: KindsCover = true;
void kindsCoverEveryNotifyType;
/* CL-853 S3: kinds the desktop app's receiver does not take (apps/desktop/src-tauri/src/apprequest.rs `KINDS`): never sent there, so the
   app never answers `bad-kind`. Until the app learns the kind (its own change, a cargo build), the owner gets NO system notification for it
   inside the desktop app: only the window title's unread count moves. In a browser it shows as any other. */
const NOT_IN_APP: readonly NotifyType[] = ["access_restriction", "plugin_left_out", "intake"];
export const APP_CALLBACK = "__crewhubApp";
const TAG = /^[A-Za-z0-9_-]{1,40}$/;
const NONCE = /^[0-9a-f]{32}$/;
const GAP_MS = 150;
const MAX_PENDING_NOTIFY = 20;
/* A click handler waits until its notification is clicked or this long (macOS keeps a notification in the Notification Centre far longer, but the page that made the handler is long gone by then). A live handler is
   never dropped to make room: at MAX_CLICKS live handlers a NEW registration is refused (and counted), expiry is checked when a handler is registered and again when one is used. */
const CLICK_TTL_MS = 60 * 60 * 1000;
const MAX_CLICKS = 2_000;

let current: AppNotificationState | null = null;
let nonce: string | null = null;
const listeners = new Set<() => void>();
const clicks = new Map<string, { run: () => void; at: number }>();
interface Waiting {
  verb: "state" | "ask" | "test" | "notify";
  tag?: string;
  url: string;
}
const waiting: Waiting[] = [];
let dropped = 0;
let refusedClicks = 0;
let pumping = false;
let navigate: (url: string) => void = (url) => window.location.assign(url);

/** True once the app has told this page the state and the nonce: the page is inside the app window. */
export const inApp = () => current !== null && nonce !== null;
export const appState = () => current;
export function subscribeApp(listener: () => void): () => void {
  listeners.add(listener);
  return () => void listeners.delete(listener);
}

function announce(what: unknown, a: unknown, b: unknown) {
  if (what === "state" && typeof a === "string" && STATES.includes(a) && typeof b === "string" && NONCE.test(b)) {
    current = a as AppNotificationState;
    nonce = b;
    for (const listener of listeners) listener();
  } else if (what === "click" && typeof a === "string" && (KINDS as readonly string[]).includes(a) && typeof b === "string" && TAG.test(b)) {
    const handler = clicks.get(b);
    clicks.delete(b);
    if (handler && Date.now() - handler.at <= CLICK_TTL_MS) handler.run(); // an expired handler is not run
  }
}
if (typeof window !== "undefined" && !Object.prototype.hasOwnProperty.call(window, APP_CALLBACK)) {
  Object.defineProperty(window, APP_CALLBACK, { value: Object.freeze(announce), enumerable: false, writable: false, configurable: false });
}

function pump() {
  const next = waiting.shift();
  if (next === undefined) {
    pumping = false;
    if (dropped > 0) {
      console.warn(`crewhub: ${dropped} notification request(s) for the app were dropped (too many at once)`);
      dropped = 0;
    }
    return;
  }
  pumping = true;
  navigate(next.url);
  setTimeout(pump, GAP_MS);
}
function enqueue(item: Waiting) {
  if (item.verb === "notify") {
    const same = waiting.findIndex((w) => w.verb === "notify" && w.tag === item.tag);
    if (same >= 0) waiting.splice(same, 1); // the newer notification of the same tag replaces the waiting one
    if (waiting.filter((w) => w.verb === "notify").length >= MAX_PENDING_NOTIFY) {
      waiting.splice(waiting.findIndex((w) => w.verb === "notify"), 1); // the oldest waiting notification goes, never a state, ask or test
      dropped += 1;
    }
  } else {
    const same = waiting.findIndex((w) => w.verb === item.verb);
    if (same >= 0) waiting.splice(same, 1); // one of each waits
  }
  waiting.push(item);
  if (!pumping) pump();
}

/** Ask the app (`state`: the state again, `ask`: macOS's permission prompt, `test`: a test notification). False outside the app. */
export function askApp(verb: "state" | "ask" | "test"): boolean {
  if (!inApp()) return false;
  enqueue({ verb, url: `crewhub-app:${verb}?n=${encodeURIComponent(nonce ?? "")}` });
  return true;
}

/** Ask the app to post the notification of one event; `onClick` runs when the person clicks it (the app tells the page). False outside the app, for a kind that is not on the closed list, or for a tag the app would refuse. */
export function notifyApp(kind: NotifyType, tag: string, onClick: () => void): boolean {
  if (!inApp() || !(KINDS as readonly string[]).includes(kind) || NOT_IN_APP.includes(kind) || !TAG.test(tag)) return false;
  const now = Date.now();
  for (const [key, handler] of clicks) if (now - handler.at > CLICK_TTL_MS) clicks.delete(key);
  if (clicks.size >= MAX_CLICKS && !clicks.has(tag)) {
    refusedClicks += 1; // no live handler is dropped to make room; one counted line a second at most
    if (refusedClicks === 1) {
      setTimeout(() => {
        console.warn(`crewhub: ${refusedClicks} notification(s) for the app were not made (too many waiting for a click)`);
        refusedClicks = 0;
      }, 1000);
    }
    return false;
  }
  clicks.set(tag, { run: onClick, at: now });
  enqueue({ verb: "notify", tag, url: `crewhub-app:notify?k=${encodeURIComponent(kind)}&t=${encodeURIComponent(tag)}&n=${encodeURIComponent(nonce ?? "")}` });
  return true;
}

/** Tests only: the way a request leaves the page, and a clean slate. */
export function resetAppBridgeForTest(send?: (url: string) => void) {
  current = null;
  nonce = null;
  clicks.clear();
  waiting.length = 0;
  dropped = 0;
  refusedClicks = 0;
  pumping = false;
  navigate = send ?? ((url) => window.location.assign(url));
}
