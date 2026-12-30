/* Live updates (PLAN §9). Network failures fall back to polling. A tab the server refuses a stream refreshes at a slow
   pace of its own, never at each try, until one successful connection catches the page up. */
import { useQueryClient, type InvalidateQueryFilters, type QueryKey } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { followStream, STREAM_URL, type StreamControl, type StreamStatus } from "../api/stream";
import { threadKeys, onboardingKey, tutorialKey, deployKeys, activityKeys, archiveKeys, boardKeys, dmKeys, featureKeys, featureStateKeys, healthKeys, keys, labelKeys, milestoneKeys, miscKeys, agentKeys, projectExtraKeys, projectKeys, releaseKeys, repoKeys, reportKeys, scheduledKeys, ticketKeys, ticketListKeys, waitingKeys, rolesSwitchKey, rolesReadyKey } from "../api/keys";
import { pluginKeys } from "../api/plugins";
import { ticketKeyQuery } from "../api/ticketKeys";
import type { Envelope } from "../api/types";
import { goTo } from "./nav";
import { inApp, subscribeApp } from "./appBridge";
import { onlyInView } from "./queryFocus";
import { browserEnv, chooseEnv, createCoordinator, createNotifier, desktopEnv, tabInBackground } from "./notifier";
import { useSession } from "./session";

/* Marker key: every ["ticket", ref] detail query, and nothing under it (["ticket", ref, "comments" | …]). */
export const TICKET_DETAILS = "ticket:details";

export function filterFor(key: QueryKey): InvalidateQueryFilters {
  if (key.length === 1 && key[0] === pluginKeys.all[0]) return { queryKey: key, exact: true };
  return key[0] === TICKET_DETAILS ? { queryKey: ticketKeys.all, predicate: (q) => q.queryKey.length === 2 } : { queryKey: key };
}

export const POLL_MS = 30_000;
/* CL-924: a page in view never stands still. How long until everything on it is read again, by its state: refused a
   stream, or in view while the person works in another window and without one; in view with a stream (then events still
   come at once, and only what polls by itself is read). */
export const UNSERVED_POLL_MS = 60_000;
export const IN_VIEW_POLL_MS = 120_000;
const TICK_MS = 5_000;
/* The server frees the place of another tab a moment after that tab let go. */
const ROOM_MS = 1_000;
const DEBOUNCE_MS = 150;
const RETURN_REFETCH_MS = 10_000;

const AGENT_LIST_EVENTS: ReadonlySet<string> = new Set(["agent.created", "agent.updated", "agent-membership.updated", "agent-right.granted", "agent-right.revoked", "lane.updated"]);

/* Query keys an event makes stale. Prefix keys: ["board", slug] also matches every filter variant. */
export function invalidationsFor(e: Envelope): QueryKey[] {
  /* A status change can start or stop a spinner: the boards and the ticket detail show it (not the list, comments,
     history or progress: `flush` narrows the bare ["ticket"] to detail queries). */
  // AG10a filters these events to participants; text is fetched through the DM API.
  if (e.type.startsWith("dm.") || typeof e.payload.dmThreadId === "string") return [dmKeys.messagesAll, dmKeys.threads];
  /* A host report whose content changed (CL-43 O3a): the Tools page, the wizard's environment step and the project folder checks (O7) refetch (and the facts of the
     steps); an unchanged one emits nothing, the page polls. An onboarding write changes the steps (CL-43 O5). */
  if (e.type === "thread.written" || e.type === "thread.changed") return [threadKeys.all]; // CL-969: it says which thread and which number, never a word of it
  if (e.type === "host.reported") return [keys.tools, ["onboarding"], projectExtraKeys.foldersAll];
  if (e.type === "onboarding.updated") return [["onboarding"]];
  /* A terminal login asked the owner for something, or it was decided (CL-298): the approval cards refetch at once (the 5 s poll stays as the fallback). */
  if (e.type === "owner-request.updated") return [["owner-requests", "pending"]];
  /* A lane create moved (CL-79c): the New project wizard's result card, and the agents' actions. */
  if (e.type === "agent-action.updated") return [agentKeys.inventory];
  if (e.type === "team.updated") return [miscKeys.team, ["postman"], boardKeys.all, [TICKET_DETAILS], dmKeys.summaryAll];
  /* A status line is not activity (the feed hides it): only the ticket's own Progress tab changes. */
  if (e.type === "ticket.progress") return e.ticket ? [ticketKeys.progress(e.ticket.key), ticketKeys.progress(e.ticket.id)] : [];
  const out: QueryKey[] = [activityKeys.all, waitingKeys.all];
  /* Agent administration (CL-124; ADMIN_EVENT_TYPES: only an enabled human admin's stream carries these). They fall through to everything below (as they always did) and add the lists they change:
     an agent made or changed (name, flags, lead, picture, disabled), its project membership, its rights, its lane: the agents list and the inventory of Settings > Agents; for a made or changed agent
     also the people list (an agent is one of its principals: its name and whether it is disabled). */
  if (AGENT_LIST_EVENTS.has(e.type)) out.push(agentKeys.all, agentKeys.inventory);
  if (e.type === "agent.created" || e.type === "agent.updated") out.push(miscKeys.principals);
  if (e.type === "agent.updated") out.push(projectKeys.all, milestoneKeys.all, ["milestones"]); // whether the lead of a project, or the owner of a milestone, is switched off
  /* A project feature was set (the server sends it to human admins only): the project's flags (the Releases, milestones and deploy tabs, the Features card). */
  if (e.type === "feature.updated" && e.project) out.push(featureKeys.project(e.project.slug), featureStateKeys.project(e.project.slug)); // the tabs and pages; the Limits card; the feature table (CL-849). The plugin, automations and scheduled-tasks switches send no event of their own.
  /* An installation flag was set (CL-724: `feature.updated` without a project, human admins only, the key and never the value): that flag's one entry refetches. */
  if (e.type === "feature.updated" && !e.project && typeof e.payload.key === "string") out.push(featureKeys.global(e.payload.key));
  // The agent write boundary says why its setting does not count while the project roles are on.
  if (e.type === "feature.updated" && !e.project && e.payload.key === "roles_enforced") out.push(featureKeys.global("agent_write_boundary"), rolesSwitchKey);
  // Turning the roles on needs that boundary, so what is still missing changes with it.
  if (e.type === "feature.updated" && !e.project && e.payload.key === "agent_write_boundary") out.push(rolesReadyKey);
  /* The scheduled-tasks brake is a reason on every project's table row (CL-849): its change refreshes every project's catalogue; an archived or restored project changes its own. */
  if (e.type === "feature.updated" && !e.project && e.payload.key === "scheduled_tasks_paused") out.push(featureStateKeys.all);
  // Archiving or restoring the only project with a receipt changes the installation's review card.
  if ((e.type === "project.archived" || e.type === "project.restored") && e.project) out.push(featureStateKeys.project(e.project.slug), pluginKeys.all);
  if (e.project) out.push(boardKeys.project(e.project.slug), ticketListKeys.all, projectKeys.all);
  /* Milestones (CL-37, R20). Any event of a project can move the lists and their counts; a ticket event also the open
     milestone pages (detail, progress, tickets) and the burn-up (a prefix: whatever is mounted); a ticket that moved between
     milestones names both; `milestone.*` names its own; a hand-off shows in the deliveries. */
  /* A deploy request moved (CL-128): the project's deploy panel; its board and tickets come with the project above. */
  if (e.type === "deploy.updated") out.push(e.project ? ["deploys", e.project.slug] : ["deploys"]);
  if (e.project) out.push(milestoneKeys.project(e.project.slug), milestoneKeys.progress(e.project.slug));
  if (e.project && e.type.startsWith("ticket.")) out.push(milestoneKeys.all);
  if (e.type === "ticket.updated") {
    const moved = e.payload.milestone as { old?: unknown; new?: unknown } | null | undefined;
    for (const id of [moved?.old, moved?.new]) if (typeof id === "string") out.push(milestoneKeys.one(id));
  }
  if (e.type.startsWith("milestone.")) {
    const { milestoneId, key } = e.payload;
    if (e.project) out.push(milestoneKeys.project(e.project.slug));
    /* The page is opened by id or by key ("CL-M3"): both spellings are its query key. */
    for (const ref of [milestoneId, key]) if (typeof ref === "string") out.push(milestoneKeys.one(ref));
    if (typeof milestoneId === "string") out.push(milestoneKeys.handoffs(milestoneId));
  }
  if (e.project && (e.type === "delivery.created" || e.type === "delivery.updated")) out.push(milestoneKeys.handoffsAll);
  /* An agent's "works on" list (desktop chat, phone Team sheet; CL-476): a ticket created, moved, assigned or closed, or a comment (it orders the list and feeds the excerpts), changes it. A prefix: the event does not name the agent. */
  if (e.type.startsWith("ticket.") || e.type.startsWith("comment.")) out.push(dmKeys.summaryAll);
  if (e.ticket) out.push(ticketKeys.one(e.ticket.key), ticketKeys.one(e.ticket.id), ticketKeyQuery(e.ticket.key)); // the card of a key in a text (CL-114)
  /* Watchdog (CL-27): a stall or a resume changes cards, the ticket header and the Dashboard's Stalled card. A stale probe emits no
     event at all; the 60 s poll below covers that. */
  if (e.type === "ticket.stalled" || e.type === "ticket.resumed") out.push(healthKeys.watchdog, [TICKET_DETAILS]); // the boards come with the event's project above
  /* Archive (CL-21): the Archive list and the "Archive all" preview change with every archive and unarchive. */
  if ((e.type === "ticket.archived" || e.type === "ticket.unarchived") && e.project) out.push(archiveKeys.project(e.project.slug), archiveKeys.preview(e.project.slug));
  /* Project administration (CL-26), each event its own keys: a project change refreshes the projects (list, page, sidebar names), a
     repo change the repos, a label change the labels; all three refresh the project's History, and nothing else (the sidebar's own
     preferences are not touched: a refetch could clobber a save in flight). `project.reordered` has no project of its own. */
  const history: QueryKey = e.project ? projectExtraKeys.history(e.project.slug) : projectExtraKeys.historyAll;
  if (e.type.startsWith("project.")) out.push(projectKeys.all, history, e.project ? projectExtraKeys.folders(e.project.slug) : projectExtraKeys.foldersAll); // its folders changed: the machine's check is void or new
  else if (e.type.startsWith("repo.")) out.push(repoKeys.all, history);
  else if (e.type.startsWith("label.")) out.push(e.project ? labelKeys.project(e.project.slug) : labelKeys.all, history);
  /* The tutorial's ticks come from events on its tickets: any ticket or comment event may move one. */
  if (e.type.startsWith("ticket.") || e.type.startsWith("comment.")) out.push(["tutorial"]);
  /* Reports (CL-498): a report event names the project and the report's number; the list, the page and its comments follow. */
  if (e.type.startsWith("report.")) {
    const number = e.payload.number;
    out.push(e.project ? reportKeys.project(e.project.slug) : reportKeys.all);
    if (e.project && typeof number === "number") out.push(reportKeys.one(e.project.slug, number), reportKeys.comments(e.project.slug, number), reportKeys.revisions(e.project.slug, number));
  }
  /* Release events hang off the carrier ticket; its keys are added above. */
  if (e.type.startsWith("release.")) {
    const releaseId = e.payload.releaseId;
    if (e.project) out.push(releaseKeys.project(e.project.slug));
    if (typeof releaseId === "string") out.push(releaseKeys.one(releaseId));
  }
  return out;
}

const POLLED: QueryKey[] = [threadKeys.all, featureStateKeys.all, dmKeys.messagesAll, dmKeys.threads, featureKeys.global("bubbles"), dmKeys.summaryAll, boardKeys.all, ticketListKeys.all, activityKeys.all, waitingKeys.all, ticketKeys.all, projectKeys.all, archiveKeys.all, releaseKeys.all, labelKeys.all, repoKeys.all, projectExtraKeys.historyAll, healthKeys.watchdog, milestoneKeys.lists, milestoneKeys.progressAll, milestoneKeys.all, milestoneKeys.handoffsAll, reportKeys.all, reportKeys.oneAll, reportKeys.commentsAll, reportKeys.revisionsAll, onboardingKey, tutorialKey, deployKeys.all, scheduledKeys.all]; // ["tools"] polls itself (useTools)
/* What only a start of the server changes, without any event: whether the scheduler is there (the notice on the Scheduled page, the reason in the Features table). A restart takes less
   time than the poll, so every new connection asks for these again. Threads too: a page that was only just open can miss what happened while the connection was gone, and an erased text may not stay on it. */
const AFTER_A_NEW_CONNECTION: QueryKey[] = [scheduledKeys.all, featureStateKeys.all, threadKeys.all];
/* The watchdog's own poll, live or not: a probe that went quiet flips `monitoring` without any event. */
export const WATCHDOG_POLL_MS = 60_000;

const LiveContext = createContext<StreamStatus>("polling");
const RetryContext = createContext<() => void>(() => {});

export const useLiveStatus = () => useContext(LiveContext);
export const useRetryStream = () => useContext(RetryContext);

export function EventsProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const { status, principal } = useSession();
  const [live, setLive] = useState<StreamStatus>("polling");
  const control = useRef<StreamControl | undefined>(undefined);
  const retry = useCallback(() => control.current?.retry(), []);
  /* CL-853 S3: a restricted person reaches no stream (the server refuses it): none is opened, and nothing polls. */
  const authed = status === "authed" && !principal?.restricted;

  useEffect(() => {
    if (!authed) return;
    const ctl = new AbortController();
    let current: StreamStatus = "polling";
    let parked = false;
    let catchUp = false;
    let connected = false; // the first connection finds what was just loaded
    let lastRound = Date.now();
    let roomTimer: ReturnType<typeof setTimeout> | undefined;
    let stream: StreamControl | undefined;
    const pending = new Map<string, QueryKey>();
    let flushTimer: ReturnType<typeof setTimeout> | undefined;
    const flush = () => {
      flushTimer = undefined;
      if (document.hidden) {
        catchUp = true;
        return;
      }
      for (const queryKey of pending.values()) void qc.invalidateQueries(filterFor(queryKey));
      pending.clear();
    };
    /* A replay after a reconnect can carry hundreds of events: coalesce them into one round of refetches. */
    const queue = (keys: QueryKey[]) => {
      for (const k of keys) pending.set(JSON.stringify(k), k);
      flushTimer ??= setTimeout(flush, DEBOUNCE_MS);
    };
    /* Only people have notifications (`notify=1`); the server marks the events, the notifier decides to show one. */
    const coordinator = createCoordinator({
      focused: () => !tabInBackground(),
      visible: () => inApp() || !document.hidden,
      onStream(active) {
        const resumed = parked && active;
        parked = !active;
        if (parked) catchUp = true;
        stream?.setPaused(parked);
        if (resumed) stream?.retry(); // it may still wait after an old refusal
      },
      onRoom() {
        clearTimeout(roomTimer);
        roomTimer = setTimeout(() => stream?.retry(), ROOM_MS);
      },
    });
    const unsubscribe = subscribeApp(coordinator.announceFocus);
    const openTicket = (key: string) => goTo(`/t/${encodeURIComponent(key)}`);
    /* In the desktop app (it announces itself) the app posts them; in a browser the browser does. */
    const notifier = createNotifier(chooseEnv(browserEnv(openTicket, coordinator), desktopEnv(openTicket), inApp));
    const refresh = () => {
      catchUp = document.hidden || current === "limited"; // refused: once more when the stream comes
      if (document.hidden) return;
      lastRound = Date.now();
      queue(POLLED);
    };
    /* What polls by itself, once: in a window that is only in view its own timer rests (`queryFocus.ts`). */
    const readPolled = () => void qc.refetchQueries({
      type: "active", stale: true,
      predicate: (q) => q.observers.some(({ options: { refetchInterval: every } }) => Boolean(typeof every === "function" ? every(q) : every)),
    }, { cancelRefetch: false });
    const round = () => {
      lastRound = Date.now();
      readPolled();
      if (current === "live") void qc.invalidateQueries({ queryKey: healthKeys.watchdog });
      else refresh();
    };
    const foreground = () => !document.hidden && (document.hasFocus() || inApp());
    const poll = setInterval(() => {
      if (document.hidden) return;
      const waited = Date.now() - lastRound;
      if (onlyInView()) {
        if (waited >= (current === "live" ? IN_VIEW_POLL_MS : UNSERVED_POLL_MS)) round();
      } else if (current !== "live" && waited >= (current === "polling" ? POLL_MS : UNSERVED_POLL_MS)) refresh();
    }, TICK_MS);
    const watchdogPoll = setInterval(() => current !== "limited" && foreground() && void qc.invalidateQueries({ queryKey: healthKeys.watchdog }), WATCHDOG_POLL_MS);
    /* Back from a background tab: catch up, but only after a real absence. Tab visibility also flickers for a
       moment at start-up and under load, and a refetch then can land on top of a fresh mutation result. */
    let hiddenAt = document.hidden ? Date.now() : null;
    /* CL-488: iOS freezes a home-screen web app in the background. The stream is dead but the idle timer was frozen too, so the
       status says "live" for up to 45 s after the return. Whatever the status says, a real absence (or a last byte older than
       the idle limit by the wall clock) drops the stream, reconnects from the last seq and refetches what is on the screen. */
    const resume = (persisted: boolean) => {
      const away = hiddenAt !== null && Date.now() - hiddenAt >= RETURN_REFETCH_MS;
      coordinator.announceFocus();
      if (parked) return;
      stream?.retry();
      const stale = stream?.reconnectIfStale() ?? false;
      if (!stale && (away || persisted)) stream?.reconnect();
      /* At once, not at the first message of the new stream: that can take a whole heartbeat. What happens until then
         comes with its replay, and refreshes by itself. */
      const owed = catchUp && (current !== "limited" || Date.now() - lastRound >= RETURN_REFETCH_MS);
      if (away || persisted || owed) refresh();
    };
    const onVisible = () => {
      if (document.hidden) {
        hiddenAt = Date.now();
        coordinator.announceFocus();
        return;
      }
      notifier.clear();
      resume(false);
      hiddenAt = null;
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("pagehide", coordinator.leave);
    const onPageShow = (e: PageTransitionEvent) => {
      coordinator.back();
      if (e.persisted) resume(true); // restored from the back/forward cache: the page was frozen whole
    };
    window.addEventListener("pageshow", onPageShow);
    const onFocus = () => {
      notifier.clear();
      coordinator.announceFocus();
      if (!document.hidden && !inApp() && Date.now() - lastRound >= DEBOUNCE_MS) round(); // a click or a key in a window that was only in view
    };
    window.addEventListener("focus", onFocus);
    window.addEventListener("blur", coordinator.announceFocus);
    void followStream({
      signal: ctl.signal,
      url: `${STREAM_URL}?notify=1`,
      onEvent: (e) => {
        queue(invalidationsFor(e));
        coordinator.handled(e.seq);
        if (coordinator.isNews(e.seq)) notifier.handle(e);
      },
      onStatus: (s) => {
        current = s;
        setLive(s);
        coordinator.setLive(s === "live");
        if (s === "limited") catchUp = true;
        if (s === "polling") connected = true; // broken before its first sign of life: the next one is a new connection too
        if (s === "live") {
          if (catchUp) refresh();
          else if (connected) queue(AFTER_A_NEW_CONNECTION);
          connected = true;
        }
      },
      onResync: refresh,
      /* CL-853 S3: a 403 on the stream is a person marked restricted since: reload /me, and the shell shows the restricted page */
      onForbidden: () => void qc.invalidateQueries({ queryKey: keys.me }),
      onControl: (c) => {
        stream = control.current = c;
        stream.setPaused(parked);
      },
    });
    return () => {
      ctl.abort();
      setLive("polling");
      control.current = undefined;
      unsubscribe();
      clearInterval(poll);
      clearInterval(watchdogPoll);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("pagehide", coordinator.leave);
      window.removeEventListener("pageshow", onPageShow);
      window.removeEventListener("focus", onFocus);
      window.removeEventListener("blur", coordinator.announceFocus);
      coordinator.close();
      notifier.clear();
      clearTimeout(flushTimer);
      clearTimeout(roomTimer);
    };
  }, [authed, principal?.id, qc]);

  return (
    <LiveContext.Provider value={authed ? live : "polling"}>
      <RetryContext.Provider value={retry}>{children}</RetryContext.Provider>
    </LiveContext.Provider>
  );
}
