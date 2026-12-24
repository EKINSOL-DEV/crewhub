/* Browser notifications (CL-13, v1: while a tab is open). The server marks the events that concern this person
   (`notify` on the envelope: prefs, do not disturb and "never your own action" are decided there). This module decides
   only whether to show one: this browser has them on, the tab is in the background, and no other tab shows it too. */
import { translate } from "../i18n";
import { AGENT_NAME, type Envelope, type NotifyType } from "../api/types";
import { intakePath } from "../intake/navigation";
import { appState, notifyApp } from "./appBridge";

/* CL-772: a lane alert's id (`lv_` + 12 Crockford characters, the server's `new_id`) and the closed categories of a blocked lane's alert
   (`domain/lanes.py` CATEGORY and RULE_CATEGORY, and "blocked"): anything else is never put into a notification. */
const PLUGIN_ID = /^[a-z0-9-]{2,24}$/;
const LANE_ALERT_ID = /^lv_[0123456789ABCDEFGHJKMNPQRSTVWXYZ]{12}$/;
const LANE_CATEGORIES: readonly string[] = ["approval dialog", "question form", "trust dialog", "at capacity", "model switch", "error", "blocked"];

export const DEVICE_KEY = "chl.notify.device";
export const DEVICE_EVENT = "chl:notify-device";

/** CL-856: what an Intake notice says, and the page its click opens. Null: the first page this person has, for the second person their request. */
export const INTAKE_PAGES = {
  request: "inbox", answered: "inbox", followup: "inbox", person_needed: "inbox", correction_waiting: null, correction_retracted: null, withdrawn: null, question: "requests", accepted: "requests", declined: "requests", reply: "requests", reply_kept: "requests", reply_new: "requests", reply_refused: "requests", ticket_rejected: "requests", ticket_reopened: "requests", correction_confirmed: "inbox", correction_refused: "inbox", correction_lapsed: "inbox", correction_erased: null, policy_published: "policies", prompt_published: "prompts", rules_looser: null, record_stopped: null, record_off: null, erase_waits: null,
} as const;
type IntakePageName = (typeof INTAKE_PAGES)[keyof typeof INTAKE_PAGES];
const goToIntake = (slug: string, name: IntakePageName) => window.location.assign(intakePath(slug, name ? { name } : undefined));

export interface ShowArgs {
  /** The server's kind of event (the desktop app picks its own text from it). */
  kind?: NotifyType;
  title: string;
  body: string;
  tag: string;
  onClick: () => void;
}

export interface NotifierEnv {
  /** This browser wants them: supported, permission granted and not switched off here. */
  enabled(): boolean;
  /** The tab is hidden or unfocused. */
  background(): boolean;
  /** This tab is the one that shows them: the leader of this browser's tabs, and no other tab is being looked at. */
  shouldShow(): boolean;
  show(args: ShowArgs): void;
  setUnread(count: number): void;
  /** Short text after the ticket key. */
  label(e: Envelope): string;
  open(ticketKey: string): void;
  openAgents?(): void;
  /** CL-206: the agent's own page. */
  openAgent?(name: string): void;
  /** CL-853 S3: the people screen (a person was marked restricted or converted back). */
  openUsers?(): void;
  openPlugins?(): void;
  /** CL-856: a page of Intake. */
  openIntake?(slug: string, page: IntakePageName): void;
}

export interface Notifier {
  handle(e: Envelope): void;
  /** The tab is looked at again: the unread count in the title goes away. */
  clear(): void;
}

export function createNotifier(env: NotifierEnv): Notifier {
  /* Unread tickets in this tab (the tag is the ticket: a second event on it replaces the first, so it counts once). */
  const unread = new Set<string>();
  let last = 0;
  return {
    handle(e) {
      /* `last` also drops a replay after a reconnect. */
      if ((e.type === "agent_action.ambiguous" && e.notify === "agent_action_ambiguous") || (e.type === "agent_action.expired" && e.notify === "agent_action_expired")) {
        const id = e.payload.actionId;
        const name = e.payload.agentId;
        if (typeof id !== "string" || !/^aa_[0123456789ABCDEFGHJKMNPQRSTVWXYZ]{12}$/.test(id) || typeof name !== "string" || !AGENT_NAME.test(name) || e.seq <= last) return;
        last = e.seq;
        if (!env.enabled() || !env.background() || unread.has(id)) return;
        unread.add(id);
        env.setUnread(unread.size);
        const expired = e.type === "agent_action.expired";
        const go = () => (expired && env.openAgent ? env.openAgent(name) : env.openAgents?.());
        if (env.shouldShow()) env.show({ kind: e.notify, title: name, body: env.label(e), tag: id, onClick: go });
        return;
      }
      /* CL-772: the owner's notice that the coordinator's own lane has waited on its terminal for 10 minutes. It has no ticket: the tag is the
         lane alert, a click opens the COORDINATOR's page: the server's `notifyAgentId` (CL-774), never the lane's name, which for a lane bound
         to the coordinator under another name is no agent's or another agent's (without a valid id: the agents list). The body names the alert's
         CLOSED category, never any text of the screen. */
      if (e.type === "lane.alert" && e.notify === "coordinator_blocked") {
        const id = e.payload.id;
        const name = e.payload.name;
        if (typeof id !== "string" || !LANE_ALERT_ID.test(id) || typeof name !== "string" || !AGENT_NAME.test(name) || e.seq <= last) return;
        last = e.seq;
        if (!env.enabled() || !env.background() || unread.has(id)) return;
        unread.add(id);
        env.setUnread(unread.size);
        const category = typeof e.payload.category === "string" && LANE_CATEGORIES.includes(e.payload.category) ? e.payload.category : null;
        const body = category ? `${env.label(e)} (${category})` : env.label(e);
        const coordinator = typeof e.notifyAgentId === "string" && AGENT_NAME.test(e.notifyAgentId) ? e.notifyAgentId : null;
        const go = () => (coordinator && env.openAgent ? env.openAgent(coordinator) : env.openAgents?.());
        if (env.shouldShow()) env.show({ kind: e.notify, title: name, body, tag: id, onClick: go });
        return;
      }
      /* CL-853 S3: the owner's notice that an admin marked a person restricted or converted them back. It has no ticket: the tag is the
         restriction event, a click opens the people screen. Only the person's id and the closed event go into the notification. */
      if (e.type === "restriction.updated" && e.notify === "access_restriction") {
        const who = e.payload.principalId;
        const event = e.payload.event;
        if (typeof who !== "string" || !AGENT_NAME.test(who) || (event !== "set" && event !== "cleared") || e.seq <= last) return;
        last = e.seq;
        if (!env.enabled() || !env.background()) return;
        const tag = `restriction-${e.seq}`;
        unread.add(tag);
        env.setUnread(unread.size);
        if (env.shouldShow()) env.show({ kind: e.notify, title: who, body: translate("en", `notify.access_restriction.${event}`), tag, onClick: () => env.openUsers?.() });
        return;
      }
      /* CL-915: an admin's notice that the server started without an installed plugin. It has no ticket: a click opens the plugins screen.
         Only the plugin's id goes into the notification. */
      if (e.type === "plugin.left_out" && e.notify === "plugin_left_out") {
        const plugin = e.payload.pluginId;
        if (typeof plugin !== "string" || !PLUGIN_ID.test(plugin) || e.seq <= last) return;
        last = e.seq;
        if (!env.enabled() || !env.background()) return;
        const tag = `plugin-left-out-${e.seq}`;
        unread.add(tag);
        env.setUnread(unread.size);
        if (env.shouldShow()) env.show({ kind: e.notify, title: plugin, body: env.label(e), tag, onClick: () => env.openPlugins?.() });
        return;
      }
      /* CL-856: something happened to an Intake request, or its rules were published. No ticket: only the number (or the project) and what
         happened go into the notification, never a word of the request. */
      if (e.type === "intake.notice" && e.notify === "intake") {
        const { what, key, classes, held } = e.payload;
        if (typeof what !== "string" || !Object.hasOwn(INTAKE_PAGES, what) || !e.project || !AGENT_NAME.test(e.actor.id) || e.seq <= last) return;
        last = e.seq;
        if (!env.enabled() || !env.background()) return;
        const { slug, key: projectKey } = e.project;
        const tag = `intake-${e.seq}`;
        unread.add(tag);
        env.setUnread(unread.size);
        const body = translate("en", `notify.intake.${what}`, { who: e.actor.id, key: typeof key === "string" ? key : "", classes: Array.isArray(classes) ? classes.join(", ") : "", held: Number(held ?? 0) });
        if (env.shouldShow()) env.show({ kind: e.notify, title: typeof key === "string" ? key : projectKey, body, tag, onClick: () => env.openIntake?.(slug, INTAKE_PAGES[what as keyof typeof INTAKE_PAGES]) });
        return;
      }
      if (!e.notify || !e.ticket || e.seq <= last) return;
      last = e.seq;
      if (!env.enabled() || !env.background()) return;
      const ticket = e.ticket;
      unread.add(ticket.key);
      env.setUnread(unread.size);
      if (env.shouldShow()) env.show({ kind: e.notify, title: ticket.title, body: `${ticket.key} · ${env.label(e)}`, tag: ticket.key, onClick: () => env.open(ticket.key) });
    },
    clear() {
      if (unread.size === 0) return;
      unread.clear();
      env.setUnread(0);
    },
  };
}

/* -- this browser -------------------------------------------------------------------------------------------- */

export type DevicePermission = NotificationPermission | "unsupported";

export const notificationsSupported = () => typeof window !== "undefined" && "Notification" in window;
export const devicePermission = (): DevicePermission => (notificationsSupported() ? Notification.permission : "unsupported");

function read(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}
function write(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* private mode: the switch just does not stick */
  }
}

/** Switched off on purpose in this browser (a missing value = on, so granting permission is enough). */
export const deviceSwitchedOff = () => read(DEVICE_KEY) === "off";
export function setDeviceSwitch(on: boolean) {
  write(DEVICE_KEY, on ? "on" : "off");
  window.dispatchEvent(new Event(DEVICE_EVENT));
}
export const deviceEnabled = () => devicePermission() === "granted" && !deviceSwitchedOff();

/** Asks the browser (must run from a click) and switches this browser on when it is granted. */
export async function enableDevice(): Promise<DevicePermission> {
  if (!notificationsSupported()) return "unsupported";
  const result = await Notification.requestPermission();
  if (result === "granted") setDeviceSwitch(true);
  window.dispatchEvent(new Event(DEVICE_EVENT));
  return result;
}

/* One election for streams and notifications. Every visible tab may follow its own
   cursor. With all tabs hidden, keep one connected tab available for notifications.
   Hints last only for this signed-in page. No event or user is shared, only the number of the last event a tab handled:
   a tab that takes over reads what it missed to refresh its page, and shows no notice of what another tab had already. */
const CHANNEL = "chl-live";
const ALIVE_MS = 2_000;

export interface CoordinatorDeps {
  locks?: Pick<LockManager, "request"> | null;
  channel?: Pick<BroadcastChannel, "postMessage" | "close" | "addEventListener"> | null;
  now?: () => number;
  focused?: () => boolean;
  visible?: () => boolean;
  onStream?: (active: boolean) => void;
  /** Another tab gave up its connection, so there may be a free place. */
  onRoom?: () => void;
  id?: string;
}
export interface Coordinator {
  shouldShow(): boolean;
  announceFocus(): void;
  setLive(live: boolean): void;
  /** This tab handled an event of this number. */
  handled(seq: number): void;
  /** No other tab had it when this one took over. */
  isNews(seq: number): boolean;
  /** The page goes away, maybe for good: nothing else runs when a tab closes. */
  leave(): void;
  /** It was kept by the browser and is back. */
  back(): void;
  close(): void;
}
type Presence = { tab: string; visible: boolean; focused: boolean; live: boolean; seq: number };
type Message = Presence | { tab: string; closed: true; seq: number };

function localChannel(): BroadcastChannel | null {
  try {
    return typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(CHANNEL);
  } catch {
    return null;
  }
}

export function createCoordinator(deps: CoordinatorDeps = {}): Coordinator {
  const { now = Date.now, focused = () => false, visible = () => true, id = Math.random().toString(36).slice(2) } = deps;
  const channel = deps.channel === undefined ? localChannel() : deps.channel;
  const locks = deps.locks === undefined && typeof navigator !== "undefined" ? navigator.locks : deps.locks;
  const peers = new Map<string, Presence & { seen: number }>();
  let live = false;
  let closed = false;
  let gone = false;
  let seq = 0;
  let heard = 0;
  let floor = 0;
  let active = false;
  let leader = !locks;
  let release = () => {};
  const presence = (): Presence => ({ tab: id, visible: visible(), focused: focused(), live, seq });
  // Prefer a tab with an open connection so hiding the last window keeps that stream.
  const rank = (tab: Presence) => (tab.visible ? 0 : 2) + (tab.live ? 0 : 1);
  function leads() {
    if (!channel) return leader;
    const self = rank(presence());
    for (const [tab, peer] of peers) {
      // A hidden window can have its timers throttled to once a minute.
      if (now() - peer.seen >= (peer.visible ? 6_000 : 75_000)) peers.delete(tab);
    }
    for (const peer of peers.values()) {
      if (rank(peer) < self || (rank(peer) === self && peer.tab < id)) return false;
    }
    return true;
  }
  function update() {
    if (closed || gone) return;
    // Without a channel no tab knows of another one: each follows its own stream, as ever
    const next = !channel || visible() || leads();
    if (next && !active) floor = Math.max(floor, heard);
    active = next;
    deps.onStream?.(next);
  }
  function announce() {
    if (closed || gone) return;
    channel?.postMessage(presence());
    update();
  }
  channel?.addEventListener("message", (ev) => {
    const m = (ev as MessageEvent<Message>).data;
    if (closed || gone || !m || typeof m.tab !== "string" || m.tab === id || typeof m.seq !== "number") return;
    heard = Math.max(heard, m.seq);
    const before = peers.get(m.tab);
    if ("closed" in m) {
      peers.delete(m.tab);
    } else {
      if (typeof m.visible !== "boolean" || typeof m.live !== "boolean" || typeof m.focused !== "boolean") return;
      const known = peers.has(m.tab);
      peers.set(m.tab, { ...m, seen: now() });
      if (!known) channel.postMessage(presence());
    }
    update();
    // A tab holds its place from the first answer, but calls itself live only at the first message, up to 15 s later:
    // so closing or hiding is enough, whatever it said
    const after = peers.get(m.tab);
    if (before && (!after || (before.visible && !after.visible) || (before.live && !after.live))) deps.onRoom?.();
  });
  // Without a channel, Web Locks still let one background tab receive notifications.
  if (!channel && locks) {
    void locks.request(CHANNEL, () => {
      if (closed) return;
      leader = true;
      update();
      return new Promise<void>((resolve) => (release = resolve));
    }).catch(() => { leader = true; update(); });
  }
  announce();
  const timer = channel ? setInterval(announce, ALIVE_MS) : undefined;
  const leave = () => {
    if (closed || gone) return;
    active = false;
    gone = true; // the browser still says "hidden" after this: a tab that has left must not come back with it
    channel?.postMessage({ tab: id, closed: true, seq } satisfies Message);
  };
  return {
    shouldShow: () => !closed && leads() && !focused() && !Array.from(peers.values()).some((p) => p.focused),
    announceFocus: announce,
    setLive(value) {
      if (live === value) return;
      // What came while this tab had no connection, another one showed: its replay is no news here
      if (value) floor = Math.max(floor, heard);
      live = value;
      announce();
    },
    handled(value) {
      seq = Math.max(seq, value);
    },
    isNews: (value) => value > floor,
    leave,
    back() {
      if (!gone) return;
      gone = false;
      announce();
    },
    close() {
      leave();
      closed = true;
      release();
      clearInterval(timer);
      channel?.close();
    },
  };
}

const TITLE_COUNT = /^\(\d+\) /;
export function setTitleCount(count: number) {
  const base = document.title.replace(TITLE_COUNT, "");
  document.title = count > 0 ? `(${count}) ${base}` : base;
}

export const tabInBackground = () => document.hidden || !document.hasFocus();

export function browserEnv(open: (ticketKey: string) => void, coordinator: Pick<Coordinator, "shouldShow">): NotifierEnv {
  return {
    enabled: deviceEnabled,
    background: tabInBackground,
    shouldShow: coordinator.shouldShow,
    show: ({ title, body, tag, onClick }) => {
      try {
        const n = new Notification(title, { body, tag, icon: "/icon-192.png" });
        n.onclick = () => {
          window.focus();
          n.close();
          onClick();
        };
      } catch {
        /* a browser that refuses `new Notification` (some mobile ones) simply shows nothing */
      }
    },
    setUnread: setTitleCount,
    label: (e) => translate("en", `notify.short.${e.notify}`),
    open,
    openAgents: () => window.location.assign("/settings/agents"),
    openAgent: (name) => window.location.assign(`/settings/agents/${encodeURIComponent(name)}`),
    openUsers: () => window.location.assign("/settings/users"),
    openPlugins: () => window.location.assign("/settings/plugins"),
    openIntake: goToIntake,
  };
}

/* -- the desktop app (CL-453 step 2) -------------------------------------------------------------------------- */

/** Inside the app window: the app's own permission (macOS) and this window's own switch decide; the app posts the notification. */
export function desktopEnv(open: (ticketKey: string) => void): NotifierEnv {
  return {
    enabled: () => (appState() === "authorized" || appState() === "provisional") && !deviceSwitchedOff(),
    background: tabInBackground,
    shouldShow: () => true /* one window: no tab election */,
    show: ({ kind, tag, onClick }) => {
      if (kind) notifyApp(kind, tag, onClick);
    },
    setUnread: setTitleCount,
    label: (e) => translate("en", `notify.short.${e.notify}`),
    open,
    openAgents: () => window.location.assign("/settings/agents"),
    openAgent: (name) => window.location.assign(`/settings/agents/${encodeURIComponent(name)}`),
    openUsers: () => window.location.assign("/settings/users"),
    openPlugins: () => window.location.assign("/settings/plugins"),
    openIntake: goToIntake,
  };
}

/** One notifier for both: every call goes to the app's environment once the app has announced itself, else to the browser's. */
export function chooseEnv(browser: NotifierEnv, desktop: NotifierEnv, inApp: () => boolean): NotifierEnv {
  const pick = () => (inApp() ? desktop : browser);
  return {
    enabled: () => pick().enabled(),
    background: () => pick().background(),
    shouldShow: () => pick().shouldShow(),
    show: (args) => pick().show(args),
    setUnread: (count) => pick().setUnread(count),
    label: (e) => pick().label(e),
    open: (ticketKey) => pick().open(ticketKey),
    openAgents: () => pick().openAgents?.(),
    openAgent: (name) => pick().openAgent?.(name),
    openUsers: () => pick().openUsers?.(),
    openPlugins: () => pick().openPlugins?.(),
    openIntake: (slug, page) => pick().openIntake?.(slug, page),
  };
}
