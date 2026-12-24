import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type KeyboardEvent, type MutableRefObject, type RefObject } from "react";
import { createPortal } from "react-dom";
import { useLocation, useNavigate } from "react-router-dom";
import { ApiError } from "../../api/client";
import { useAgents } from "../../api/agents";
import { isLiveLead, type AgentOut } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Avatar } from "../Avatar";
import { Icon } from "../Icon";
import { Button, Card, Chip, Field, isSendChord, Menu, useTabWrap } from "../primitives";
import { currentPlatform } from "../settings/testNotification";
import { BIG_STEP, type Size } from "./chatSize";
import { ChatGrip } from "./ChatGrip";
import { useChatSize } from "./useChatSize";
import { useChat } from "./queries";
import { useBubblesData, useBubblesFeature, refusalShownInChat, useConfirmedRequests, usePendingRequests, usePins } from "../../api/dm";
import { useOpenChatRequests } from "./openChat";
import { ConfirmedRequests } from "./ConfirmedRequests";
import { PendingRefusal, RequestCard } from "./RequestCard";
import { whoAsks } from "./whoAsks";
import { WhoName } from "./WhoName";
import { useMessageViewport } from "./useMessageViewport";
import { useShowRequest } from "./useShowRequest";
import { fmtSize } from "../ticket/format";
import { WithTicketKeys } from "../ticket/TicketKeyLink";
import { uploadErrorKey } from "../richtext/RichTextEditor";
import { canSend } from "./attachments";
import { isEmptyDoc, RichView } from "../ticket/Rich";
import { BlockedNote, POSTMAN, useBlockedSentence } from "../team/blocked";
import { setPhoneChatOpen } from "../../mobile/chatState";
import { TerminalView } from "../terminal/TerminalView";
import { TerminalWait } from "../terminal/TerminalWait";
import "./bubbles.css";
import "../../mobile/chat.css";
import { Time } from "../Time";
import { formatFuture } from "../../lib/time";

/* `bare` (CL-474, the phone shell): the chat windows and the open-chat event only; the Chats menu is the shell's own Chat item. */
export function Bubbles({ narrow, bare }: { narrow: boolean; bare?: boolean }) {
  const { isAdmin } = useSession();
  const feature = useBubblesFeature(isAdmin);
  return isAdmin && feature.data === true ? <EnabledBubbles narrow={narrow} bare={bare} /> : null;
}

function EnabledBubbles({ narrow, bare }: { narrow: boolean; bare?: boolean }) {
  const { t } = useT();
  const { pins, threads, agents } = useBubblesData();
  const save = usePins();
  const [active, setActive] = useState<string | null>(null);
  const [wanted, setWanted] = useState<{ requestId: string } | null>(null); // the request card another page asked to see
  const dock = useRef<HTMLElement>(null);
  const [dockHeight, setDockHeight] = useState(96);
  const opener = useRef<HTMLElement | null>(null);
  /* CL-202: the focus mode lives here, not in the Chat, so a click on another pinned icon swaps the chat and stays in it. `keys` is the open chat's
     key handler (Escape, the Tab trap), which the dock hands its keys to while the mode is on: the dock is inside the modal. */
  const [focus, setFocus] = useState(false);
  const keys = useRef<((e: KeyboardEvent<HTMLElement>) => void) | null>(null);
  const ids = pins.data?.pinnedAgentIds ?? [];
  const available = agents.data?.agents.filter((a) => isLiveLead(a)) ?? [];
  const pinned = available.filter((a) => ids.includes(a.id)).sort((a, b) => ids.indexOf(a.id) - ids.indexOf(b.id));
  const agent = available.find((a) => a.id === active);
  const unread = (id: string) => threads.data?.threads.find((th) => th.agentId === id)?.unreadCount ?? 0;
  /* CL-240: the requests that wait for the owner's click, per lead: said on the dock (a mark and the name of the button), so a closed chat is not a hidden one. */
  const requests = usePendingRequests(true);
  const confirmed = useConfirmedRequests();
  const unused = (id: string) => { const count = confirmed.data?.filter((r) => r.agent === id).length ?? 0; return count > 0 ? t(count === 1 ? "agents.request.unused.one" : "agents.request.unused.other", { count }) : ""; };
  const waiting = (id: string) => requests.data?.filter((r) => r.agent === id).length ?? 0;
  /* CL-949: a lead that asks something, or may still use what was confirmed, goes by its fixed name first, here, in the phone's list and at the top of its chat, as on the card. */
  const nameNow = (a: AgentOut) => { const asks = [...(requests.data ?? []), ...(confirmed.data ?? [])].find((r) => r.agent === a.id); return asks ? whoAsks(t, asks.agent, asks.agentName) : a.displayName; };
  /* CL-285 C: a lead whose pane waits on a question of its own (a fresh team snapshot says `blocked`): the dot, and the sentence in the button's name. */
  const blocked = useBlockedSentence();
  const openName = (a: AgentOut) => waiting(a.id) > 0 ? t("agents.bubbles.openRequests", { name: nameNow(a), count: unread(a.id), requests: waiting(a.id) }) : t("agents.bubbles.open", { name: nameNow(a), count: unread(a.id) });
  const nameOf = (a: AgentOut) => [openName(a), unused(a.id), blocked(a.id)].filter(Boolean).join(". ");
  const total = pinned.reduce((n, a) => n + unread(a.id), 0);
  const open = (id: string, requestId?: string) => { setWanted(requestId ? { requestId } : null); const focused = document.activeElement as HTMLElement; opener.current = focused.closest(".menu-wrap")?.querySelector("button") ?? focused; setActive(id); };
  /* The focus goes back to what opened the chat; if that is gone (the phone's chat can switch who you talk to from a menu that unmounts), to the menu-bar's Chat item. */
  const giveFocusBack = () => (opener.current?.isConnected ? opener.current : document.querySelector<HTMLElement>("[data-chat-item]"))?.focus();
  /* The phone's screen makes the page under it inert until its cleanup has run (after this commit), so its focus goes back one frame later; the window's is immediate, as before. */
  const close = () => { setActive(null); setFocus(false); if (narrow && bare) requestAnimationFrame(giveFocusBack); else giveFocusBack(); };
  /* Choosing another lead from INSIDE the phone's chat keeps the original opener (the menu that chose it goes away with the old chat). */
  const switchTo = (id: string) => { setWanted(null); setActive(id); };
  /* CL-281 B: another page asks to open a chat (`openChat(agentId)`), or the address does (`?chat=<agent id>`, L1: a page that frames the app):
     only an agent of this chat's own list opens; nothing else travels (`openChat.ts`). */
  const openRef = useRef(open);
  openRef.current = open;
  const availableIds = available.map((a) => a.id).join(",");
  useOpenChatRequests(availableIds, openRef);
  const pin = (id: string) => save.mutate({ agentId: id, pinned: true });
  const pinItems = available.filter((a) => !ids.includes(a.id)).map((a) => ({ label: t("agents.bubbles.pinAgent", { name: a.displayName }), onSelect: () => pin(a.id) }));
  const featureOff = [pins.error, threads.error, save.error].some((e) => e instanceof ApiError && e.code === "feature_off");
  useLayoutEffect(() => {
    const node = dock.current;
    if (!node || narrow) return;
    const measure = () => setDockHeight(node.getBoundingClientRect().height);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [narrow, pins.data, agents.data, featureOff]);
  if (featureOff || !pins.data || !agents.data) return null;
  return <>
    {narrow ? bare ? null : <Menu name={t("agents.bubbles.chats")} trigger={{ label: t("agents.bubbles.chats"), icon: <Icon name="inbox" />, ariaLabel: t("agents.bubbles.total", { count: total }), variant: "ghost" }} items={[
      ...pinned.map((a) => ({ label: openName(a), onSelect: () => open(a.id) })),
      { group: t("agents.bubbles.pin") }, ...pinItems,
    ]} /> : createPortal(<aside ref={dock} id="bubble-dock" className="dock" data-focus={focus && !narrow ? "" : undefined} aria-label={t("agents.bubbles.chats")} onKeyDown={(e) => { if (focus && !narrow) keys.current?.(e); }}>
      {pinned.map((a) => <div className="dock-bubble" key={a.id}>
        <Button variant="avatar" pressed={active === a.id} aria-label={nameOf(a)} title={nameOf(a)} onClick={() => active === a.id ? (focus ? undefined : close()) : open(a.id)}>
          <Avatar kind="agent" name={a.displayName} size="lg" />
        </Button>
        {blocked(a.id) ? <span className="dock-dot" data-presence="blocked" aria-hidden="true"><Icon name="alert" size="sm" /></span> : <span className="dock-dot" data-presence={a.lastSeenAt ? "idle" : "offline"} aria-hidden="true" />}
        {unread(a.id) > 0 && <span className="badge badge-accent dock-badge" aria-hidden="true">{unread(a.id)}</span>}
        {waiting(a.id) > 0 && <span className="badge badge-accent dock-request" aria-hidden="true" title={openName(a)}><Icon name="alert" size="sm" />{waiting(a.id) > 1 ? waiting(a.id) : null}</span>}
      </div>)}
      <Menu name={t("agents.bubbles.pin")} trigger={{ label: "…", ariaLabel: t("agents.bubbles.pin"), variant: "ghost" }} items={pinItems} />
    </aside>, document.body)}
    {save.isError && <span role="alert">{t("agents.bubbles.pinError")}</span>}
    {agent && createPortal(<Chat key={`${agent.id}-${narrow}`} agent={agent} narrow={narrow} screen={narrow && bare === true} leads={available} onSwitch={switchTo} nameNow={nameNow} hintOf={(a) => [unread(a.id) > 0 ? t("agents.bubbles.hintUnread", { count: unread(a.id) }) : "", waiting(a.id) > 0 ? t("agents.bubbles.hintRequests", { count: waiting(a.id) }) : "", unused(a.id)].filter(Boolean).join(" · ")} dockHeight={dockHeight} dock={dock} keys={keys} focus={focus && !narrow} setFocus={setFocus} wanted={wanted} pinned={ids.includes(agent.id)} onClose={close} onPin={() => save.mutate({ agentId: agent.id, pinned: !ids.includes(agent.id) })} />, document.body)}
  </>;
}

function Chat({ agent, narrow, screen, leads, nameNow, hintOf, onSwitch, dockHeight, dock, keys, focus, setFocus, wanted, pinned, onClose, onPin }: { agent: AgentOut; narrow: boolean; screen: boolean; leads: AgentOut[]; nameNow: (a: AgentOut) => string; hintOf: (a: AgentOut) => string; onSwitch: (id: string) => void; dockHeight: number; dock: RefObject<HTMLElement | null>; keys: MutableRefObject<((e: KeyboardEvent<HTMLElement>) => void) | null>; focus: boolean; setFocus: (on: boolean) => void; wanted: { requestId: string } | null; pinned: boolean; onClose: () => void; onPin: () => void }) {
  const { t } = useT();
  const { principal, isOwner } = useSession();
  const navigate = useNavigate();
  const location = useLocation();
  /* CL-532 F: the owner may open the terminal of an agent whose lane names a computer that holds it (`terminal`); nobody else sees the icon. */
  const canTerminal = isOwner && agent.terminal === true;
  /* Whose terminal the view shows: the chat's agent (the header icon) or the AUTHOR of a terminal-wait message (its button; derived from the author, never from a field of the message). */
  const [terminal, setTerminal] = useState<{ id: string; name: string } | null>(null);
  const authors = useAgents(isOwner);
  const terminalOf = (id: string) => isOwner && authors.data?.agents.find((a) => a.id === id)?.terminal === true;
  const { messages, summary, draft, updateDraft, submit, read, attach, removeFile } = useChat(agent.id, principal!.id);
  const pendingList = usePendingRequests(true);
  const confirmed = useConfirmedRequests().data?.filter((r) => r.agent === agent.id) ?? [];
  const pending = pendingList.data?.filter((r) => r.agent === agent.id) ?? [];
  /* CL-281: the oldest waiting request is pinned above the message field. The list has no creation time; every request lives the same time, so the earliest expiry is the oldest. */
  const oldest = [...pending].sort((a, b) => Date.parse(a.expiresAt) - Date.parse(b.expiresAt));
  /* CL-285 C: a message that is still queued waits on TWO panes, the recipient's and the postman's (a blocked postman is the real case).
     CL-772 point 4: when the blocked recipient has an open question card for this person (the summary names its ticket), the chip leads with the card; otherwise
     the sentence says to open its terminal, with the View terminal button for an owner who may open it. Never the terminal's own words. */
  const blockedSentence = useBlockedSentence();
  const openCard = summary.data?.openQuestion ?? null;
  const stuck = [
    { id: agent.id, name: agent.displayName, text: blockedSentence(agent.id) },
    ...(agent.id === POSTMAN ? [] : [{ id: POSTMAN, name: authors.data?.agents.find((a) => a.id === POSTMAN)?.displayName ?? POSTMAN, text: blockedSentence(POSTMAN, "postman") }]),
  ].filter((s): s is { id: string; name: string; text: string } => s.text !== null);
  const stuckNote = (s: { id: string; name: string; text: string }) => {
    if (s.id === agent.id && openCard) {
      const text = t("team.blocked.card", { agent: agent.displayName, key: openCard.ticketKey });
      return <BlockedNote key={s.id} text={text}><WithTicketKeys text={text} /></BlockedNote>;
    }
    return <Fragment key={s.id}>
      <BlockedNote text={s.text} />
      {terminalOf(s.id) && <Button size="sm" className="terminal-wait-open" icon={<Icon name="terminal" size="sm" />} data-testid="blocked-terminal-open" onClick={() => setTerminal({ id: s.id, name: s.name })}>{t("terminal.open")}</Button>}
    </Fragment>;
  };
  const picker = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  const [attachNote, setAttachNote] = useState("");
  const card = useRef<HTMLDivElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const close = () => { dialog.current?.close(); onClose(); };
  useTabWrap(dialog); // Tab wraps inside the phone-width dialog
  /* CL-474 slice 4, the phone's chat screen: it tells the menu-bar it is open, and it goes away when the person goes to another page. */
  const openedAt = useRef(location.pathname);
  useEffect(() => {
    if (!screen) return;
    setPhoneChatOpen(true);
    /* The page under the chat is covered: Tab and a screen reader stay out of it (the bottom menu-bar stays live). */
    const behind = [...document.querySelectorAll<HTMLElement>(".phone-shell > .main, .phone-shell > .appbar")];
    behind.forEach((el) => el.setAttribute("inert", ""));
    return () => { setPhoneChatOpen(false); behind.forEach((el) => el.removeAttribute("inert")); };
  }, [screen]);
  useEffect(() => {
    if (screen && location.pathname !== openedAt.current) close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);
  /* CL-178: the window's size (remembered per person in this browser; a phone's sheet is full screen) and the focus mode (the same node, taken over the page). */
  const win = useChatSize(principal!.id, dockHeight, !narrow);
  const [resizing, setResizing] = useState(false);
  const [note, setNote] = useState("");
  const focusButton = useRef<HTMLButtonElement>(null);
  const measure = (): Size => { const r = card.current!.getBoundingClientRect(); return { w: r.width, h: r.height }; };
  const say = (size: Size | null, edge?: "smallest" | "largest") => setNote(edge ? t(edge === "smallest" ? "agents.bubbles.sizeSmallest" : "agents.bubbles.sizeLargest") : size ? t("agents.bubbles.sizeNow", { w: Math.round((size.w / 16) * 10) / 10, h: Math.round((size.h / 16) * 10) / 10 }) : t("agents.bubbles.sizeDefault"));
  const grow = (by: number) => { const from = win.size ?? measure(); const size = win.set({ w: from.w + by, h: from.h + by }); say(size, size.w <= win.lim.min.w && size.h <= win.lim.min.h ? "smallest" : size.w >= win.lim.max.w && size.h >= win.lim.max.h ? "largest" : undefined); };
  /* A modal window keeps Tab inside: from the last control it goes to the first, from the first back (Shift) to the last. A Menu is a portal whose keys
     reach this handler too: only a key that was pressed inside the window is wrapped. */
  const wrapTab = (e: KeyboardEvent<HTMLElement>) => {
    const win = card.current;
    const bar = dock.current;
    if (!win || !(win.contains(e.target as Node) || bar?.contains(e.target as Node))) return;
    /* Tabbable: not taken out of the order with tabindex="-1" (the Menu's rows are), whatever the element is. The quick-chat bar (CL-202) is part of the trap, in document order with the window. */
    const tabbable = (root: HTMLElement | null) => root ? [...root.querySelectorAll<HTMLElement>('a[href], button, textarea, input, select, [tabindex]')].filter((el) => el.getAttribute("tabindex") !== "-1" && !(el as HTMLButtonElement).disabled && el.offsetParent !== null) : [];
    const stops = [...tabbable(win), ...tabbable(bar)].sort((a, b) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1));  // the browser's own order, so the first and the last are the real ends
    /* Tab on a row of an open Menu closes the Menu (its own rule); the focus then goes back to the Menu's trigger, not to a row that is gone. */
    const row = (e.target as HTMLElement).closest(".menu");
    if (row) {
      e.preventDefault();
      const trigger = row.closest(".menu-wrap")?.querySelector<HTMLElement>(":scope > button");
      requestAnimationFrame(() => trigger?.focus());
      return;
    }
    const [first, last] = [stops[0], stops[stops.length - 1]];
    if (!first || !last) return;
    if (e.shiftKey && (e.target === first || e.target === win)) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && e.target === last) { e.preventDefault(); first.focus(); }
  };
  const onKey = (e: KeyboardEvent<HTMLElement>) => { if (e.key === "Escape") { e.stopPropagation(); if (focus) leaveFocus(); else close(); } else if (e.key === "Tab" && focus) wrapTab(e); };
  useEffect(() => { keys.current = onKey; return () => { keys.current = null; }; });
  /* Back to the toggle once the page is live again; the frame after, so a Menu that gives the focus back to its own trigger on closing has done so first. */
  const leaveFocus = () => { setFocus(false); setNote(t("agents.bubbles.focusOff")); requestAnimationFrame(() => focusButton.current?.focus()); };
  /* Focus mode is modal: the page behind (the app and the dock) is inert, so Tab stays in the chat and a screen reader reads only the chat; menus and
     toasts are portals of their own and stay live. The message box takes the focus. */
  useEffect(() => {
    if (!focus) return;
    const behind = [document.getElementById("root")].filter((el): el is HTMLElement => !!el);  // the dock (the quick-chat bar) stays live: it is inside the modal
    behind.forEach((el) => el.setAttribute("inert", ""));
    card.current?.querySelector<HTMLTextAreaElement>("textarea")?.focus();
    setNote(t("agents.bubbles.focusOn"));
    return () => behind.forEach((el) => el.removeAttribute("inert"));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus]);
  useEffect(() => {
    const sheet = dialog.current;
    const viewport = window.visualViewport;
    if (narrow && sheet && viewport) {
      const fit = () => {
        sheet.style.setProperty("--bubble-viewport-height", `${viewport.height}px`);
        sheet.style.setProperty("--bubble-viewport-top", `${viewport.offsetTop}px`);
      };
      fit();
      viewport.addEventListener("resize", fit);
      viewport.addEventListener("scroll", fit);
      return () => { viewport.removeEventListener("resize", fit); viewport.removeEventListener("scroll", fit); };
    }
  }, [narrow]);
  useEffect(() => {
    const sheet = dialog.current;
    if (narrow) sheet?.showModal();
    if (!focus) card.current?.focus();  // a chat swapped in from the bar in focus mode keeps the focus in its message box
    return () => sheet?.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [narrow]);
  const all = useMemo(() => [...(messages.data?.pages ?? [])].reverse().flatMap((p) => p.messages), [messages.data?.pages]);
  const { bodyRef, readingHistory } = useMessageViewport(all, read.mutate, draft.text);
  useShowRequest(bodyRef, wanted, messages.isPending);
  const deliveryLabels = { queued: t("agents.bubbles.queued"), delivered: t("agents.bubbles.delivered"), answered: t("agents.bubbles.answered") };
  // These are the agent's activity tickets, not links inferred from the conversation.
  const activityTickets = new Map((summary.data?.tickets ?? []).map((ticket) => [ticket.key, { key: ticket.key, url: ticket.url, title: ticket.title }]));
  for (const comment of summary.data?.comments ?? []) {
    if (!activityTickets.has(comment.ticketKey)) activityTickets.set(comment.ticketKey, { key: comment.ticketKey, url: comment.url, title: comment.text });
  }
  const attachFiles = (files: File[]) => { attach(files); if (files.length) setAttachNote(t("chat.attached", { names: files.map((f) => f.name || "image.png").join(", ") })); };
  const sized = !narrow && win.size ? win.size : null;
  const contents = <><Card variant="chat" bleed={narrow} className="bubble-chat" style={{ "--bubble-dock-height": `${dockHeight}px`, ...(sized ? { "--chat-w": `${sized.w}px`, "--chat-h": `${sized.h}px` } : {}) } as CSSProperties} data-sized={sized ? "" : undefined} data-resizing={resizing ? "" : undefined} data-focus={focus ? "" : undefined} role={narrow ? undefined : "dialog"} aria-modal={narrow ? undefined : focus} aria-labelledby="bubble-chat-title" tabIndex={-1} ref={card} aria-owns={focus ? "bubble-dock" : undefined} onKeyDown={onKey}>
    {screen ? <header className="appbar phone-chat-bar">
      <Button variant="ghost" size="sm" iconOnly icon={<Icon name="arrow-left" />} aria-label={t("agents.bubbles.close")} onClick={close} />
      <span className="sr-only" id="bubble-chat-title">{nameNow(agent)}</span>
      <Menu className="phone-chat-who" name={t("agents.bubbles.chats")} trigger={{ label: <><Avatar kind="agent" name={agent.displayName} size="sm" /><span><WhoName id={agent.id} name={nameNow(agent)} /></span><Icon name="chevron-down" size="sm" /></>, variant: "ghost", ariaLabel: t("agents.bubbles.talkTo", { name: nameNow(agent) }) }} initialFocus="checked" items={leads.map((a) => ({ label: nameNow(a), hint: hintOf(a) || undefined, checked: a.id === agent.id, onSelect: () => onSwitch(a.id) }))} />
      {canTerminal && <Button variant="ghost" size="sm" iconOnly aria-label={t("terminal.open")} title={t("terminal.open")} aria-pressed={terminal !== null} icon={<Icon name="terminal" />} onClick={() => setTerminal((on) => (on ? null : { id: agent.id, name: agent.displayName }))} />}
      <Menu name={t("agents.bubbles.options")} align="end" trigger={{ label: "…", ariaLabel: t("agents.bubbles.options"), variant: "ghost" }} items={[
        { label: t(pinned ? "agents.bubbles.unpin" : "agents.bubbles.pin"), onSelect: onPin },
        { label: t("agents.bubbles.settings"), onSelect: () => { close(); void navigate("/settings/agents"); } },
      ]} />
    </header> : <Card.Header title={<Chip.Person person={{ kind: "agent", displayName: agent.displayName }}><WhoName id={agent.id} name={nameNow(agent)} /></Chip.Person>} titleId="bubble-chat-title" action={<div className="bubble-chat-actions">
      <Menu name={t("agents.bubbles.options")} trigger={{ label: "…", ariaLabel: t("agents.bubbles.options"), variant: "ghost" }} items={[
        { label: t(pinned ? "agents.bubbles.unpin" : "agents.bubbles.pin"), onSelect: onPin },
        ...(narrow ? [] : [
          { separator: true } as const,
          { label: t("agents.bubbles.focus"), checked: focus, onSelect: () => (focus ? leaveFocus() : setFocus(true)) },
          ...(focus ? [] : [
            { label: t("agents.bubbles.larger"), onSelect: () => grow(BIG_STEP) },
            { label: t("agents.bubbles.smaller"), onSelect: () => grow(-BIG_STEP) },
            { label: t("agents.bubbles.resetSize"), onSelect: () => { win.reset(); say(null); } },
          ]),
          { separator: true } as const,
        ]),
        { label: t("agents.bubbles.settings"), onSelect: () => { close(); void navigate("/settings/agents"); } },
      ]} />
      {canTerminal && <Button variant="ghost" iconOnly aria-label={t("terminal.open")} title={t("terminal.open")} aria-pressed={terminal !== null} icon={<Icon name="terminal" />} onClick={() => setTerminal((on) => (on ? null : { id: agent.id, name: agent.displayName }))} />}
      {!narrow && <Button ref={focusButton} variant="ghost" iconOnly aria-label={t("agents.bubbles.focus")} aria-pressed={focus} icon={<Icon name={focus ? "minimize" : "maximize"} />} onClick={() => (focus ? leaveFocus() : setFocus(true))} />}
      <Button variant="ghost" iconOnly aria-label={t("agents.bubbles.close")} icon={<Icon name="x" />} onClick={close} />
    </div>} />}
    {terminal ? <TerminalView key={terminal.id} agentId={terminal.id} name={terminal.name} onBack={() => setTerminal(null)} /> : <>
    <div className="chat-summary" aria-label={t("agents.bubbles.summary")}>
      <span className="bubble-summary-label">{t("agents.bubbles.summary")}</span>
      {[...activityTickets.values()].map((ticket) => <Chip.Link key={ticket.key} type="ticket" href={ticket.url} linkKey={ticket.key} title={ticket.title} hint={summary.data?.comments.filter((c) => c.ticketKey === ticket.key).map((c) => c.text).join("\n")} />)}
      {summary.isError && t("agents.bubbles.summaryError")}
    </div>
    <Card.Body ref={bodyRef}>
      {messages.hasNextPage && <Button size="sm" disabled={messages.isFetchingNextPage} onClick={() => { readingHistory(); void messages.fetchNextPage(); }}>{t("agents.bubbles.older")}</Button>}
      {messages.isPending && <p role="status">{t("common.loading")}</p>}
      {messages.isError && <p role="alert">{t("agents.bubbles.loadError")} <Button size="sm" onClick={() => void messages.refetch()}>{t("agents.bubbles.retry")}</Button></p>}
      <ol className="thread" aria-label={t("agents.bubbles.messages")}>
        {all.map((m) => <li className="comment" key={m.id} data-actor={m.author.kind}>
          <Avatar kind={m.author.kind} name={m.author.displayName} />
          <div className="comment-body"><div className="comment-meta"><strong>{m.author.displayName}</strong> <Time iso={m.createdAt} /></div>
            {!isEmptyDoc(m.body) ? <RichView body={m.body} compact className="bubble-message-text prose" /> : <p className="bubble-message-text"><WithTicketKeys text={m.bodyText} /></p>}
            <TerminalWait message={m} canOpen={terminalOf} onOpen={setTerminal} />
            {m.author.kind === "user" && (m.deliveryState && ["uncertain", "unroutable", "obsolete"].includes(m.deliveryState) && !m.answeredAt
              ? <Chip.Delivery delivery={{ state: m.deliveryState, ticketId: null }} />
              : <Chip tone="delivery" data-state={m.state === "answered" ? "answered" : m.state === "delivered" ? "forwarded" : "pending"} icon={<Icon name={m.state === "queued" ? "clock" : "check"} size="sm" />}>{deliveryLabels[m.state]}</Chip>)}
            {m.author.kind === "user" && !m.answeredAt && (m.deliveryState === "pending" || m.deliveryState === "claimed") && stuck.map(stuckNote)}
            {/* CL-925: it waits longer than 10 minutes; the server says why. The note above says more when the agent itself is the one that is blocked. */}
            {m.author.kind === "user" && !m.answeredAt && m.deliveryWait && !stuck.some((s) => s.id === agent.id) && <BlockedNote text={t(`agents.bubbles.waits.${m.deliveryWait}`, { name: agent.displayName })} />}
            <span className="bubble-read-marker" data-read-message={m.id} aria-hidden="true" />
            {pending.filter((r) => r.messageId === m.id).map((r) => <RequestCard key={r.id} request={r} />)}
          </div>
        </li>)}
      </ol>
      {pending.filter((r) => !all.some((m) => m.id === r.messageId)).map((r) => <RequestCard key={r.id} request={r} />)}
      <ConfirmedRequests requests={confirmed} />
    </Card.Body>
    {refusalShownInChat(pendingList.error, (agent as AgentOut & { isCrewhubLead?: boolean }).isCrewhubLead === true) ? <div className="chat-pinned" data-testid="chat-pinned"><PendingRefusal error={pendingList.error} /></div> : null}
    {oldest.length > 0 && (
      <div className="chat-pinned" data-testid="chat-pinned">
        <RequestCard key={oldest[0].id} request={oldest[0]} pinned />
        {oldest.length > 1 && <p className="hint" role="status">{t(oldest.length === 2 ? "agents.request.more.one" : "agents.request.more.other", { count: oldest.length - 1 })}</p>}
      </div>
    )}
    <form className="chat-compose" data-over={over ? "" : undefined} onSubmit={(e) => { e.preventDefault(); submit(); }}
      onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true); } }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { setOver(false); if (e.dataTransfer.files.length) { e.preventDefault(); attachFiles([...e.dataTransfer.files]); } }}>
      {draft.files.length > 0 && <ul className="chat-files" aria-label={t("chat.files")}>
        {draft.files.map((f) => { const why = f.state === "error" ? (f.error === "too_many_in_chat" ? t("chat.tooMany") : t(uploadErrorKey(f.error ?? "unknown"))) : null; return <li className="chat-file" key={f.id}>
          <Chip className="chip-file" data-state={f.state} title={why ?? f.name} icon={f.state === "uploading" ? <span className="spinner" aria-hidden="true" /> : <Icon name={f.state === "ready" ? "check" : "alert"} size="sm" />}>
            <span className="chip-file-name" title={f.name}>{f.name}</span>
            <span className="chip-meta">{f.state === "error" ? t("chat.fileFailed") : f.state === "uploading" ? t("chat.fileUploading") : fmtSize(f.size)}</span>
          </Chip>
          <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" size="sm" />} aria-label={t("chat.fileRemove", { name: f.name })} onClick={() => removeFile(f.id)} />
          {why && <p className="chat-file-error" role="alert">{why}</p>}
        </li>; })}
      </ul>}
      {over && <p className="chat-drop-hint muted text-sm" role="status">{t("chat.dropHint")}</p>}
      <input ref={picker} type="file" multiple hidden onChange={(e) => { attachFiles([...(e.target.files ?? [])]); e.target.value = ""; }} />
      <Field control="textarea" autoGrow echo rows={1} onPaste={(e) => { const files = [...e.clipboardData.files]; if (!files.length) return; if (!e.clipboardData.getData("text/plain").trim()) e.preventDefault(); attachFiles(files); }} hint={narrow ? undefined : t("agents.bubbles.sendHint", { keys: currentPlatform() === "mac" ? "⌘ Enter" : "Ctrl+Enter" })} onKeyDown={(e) => { if (isSendChord(e)) { e.preventDefault(); submit(); } }} label={t("agents.bubbles.message")} hideLabel placeholder={t("agents.bubbles.message")} value={draft.text} disabled={draft.pending} onChange={(e) => updateDraft({ text: e.target.value })} error={draft.error ? t(draft.gated ? "error.dispatch_gated" : draft.reason === "rate_limited" ? "chat.sendLimit" : draft.reason === "key_like" ? "chat.sendKeyLike" : draft.reason === "attachment_foreign" ? "chat.sendFileGone" : "agents.bubbles.sendError", draft.limit ? { n: draft.limit.n, time: formatFuture(t, new Date(draft.limit.until).toISOString(), { sentence: true }) } : undefined) : undefined} />
      <Button variant="ghost" iconOnly icon={<Icon name="paperclip" />} aria-label={t("chat.attach")} disabled={draft.pending} onClick={() => picker.current?.click()} />
      <Button variant="accent" type="submit" aria-keyshortcuts="Control+Enter Meta+Enter" disabled={!canSend(draft.text, draft.files) || draft.pending}>{t("agents.bubbles.send")}</Button>
    </form>
    </>}
    <span className="sr-only" role="status" aria-live="polite">{attachNote}</span>
  {/* Last in the tab order (the stylesheet puts it on the top-left corner), so Tab meets the header first. */}
  {!narrow && !focus && <ChatGrip measure={measure} limits={win.lim} onSize={win.set} onReset={win.reset} onDragging={setResizing} onSaid={say} />}
  <span className="sr-only" role="status" aria-live="polite">{note}</span>
  </Card>{focus && <div className="scrim" data-chat-focus onClick={leaveFocus} aria-hidden="true" />}</>;
  if (screen) return <div className="phone-chat">{contents}</div>;
  return narrow ? <dialog className="card-dialog bubble-dialog" aria-modal="true" ref={dialog} aria-labelledby="bubble-chat-title" onCancel={(e) => { e.preventDefault(); close(); }}>{contents}</dialog> : contents;
}
