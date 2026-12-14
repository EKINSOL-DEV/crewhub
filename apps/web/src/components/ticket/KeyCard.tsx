/* The hover card of a ticket key (CL-114 K2): after a short hover (mouse or pen) or keyboard focus on a key link, a floating Card (the
   existing variant `peek`, the board's card of CL-87) shows the ticket's CURRENT title, state and priority (what the lookup answers: no project, no person). The data is the
   key's lookup (`useTicketKey`): it is already there when the link was drawn, a card that opens on an answer older than 10 s asks again
   (one key, one request) and corrects itself, and a ticket event invalidates it (events.tsx), so an open card follows the ticket. Not on touch:
   a tap follows the link. The card is hoverable (the pointer may move from the link onto it; leaving both closes it after 150 ms); Esc (taken first, so a chat window stays open), a scroll of what holds the link, or a resize close it; one card at a time. `role="tooltip"`, the link points at it with aria-describedby. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useId, useRef, useState, type FocusEvent, type PointerEvent } from "react";
import { createPortal } from "react-dom";
import { loadTicketKey, ticketKeyQuery } from "../../api/ticketKeys";
import type { TicketLookupItem } from "../../api/types";
import { useT } from "../../i18n";
import { Card, Chip } from "../primitives";
import { usePlacedCard, type Place } from "../primitives/usePlacedCard";
import "./key-card.css";

export const KEY_CARD_HOVER_MS = 250;
export const KEY_CARD_FOCUS_MS = 150;
export const KEY_CARD_FRESH_MS = 10_000;
export const KEY_CARD_GRACE_MS = 150; /* leaving the link or the card closes after this, unless the pointer is on the other one (WCAG 1.4.13: hoverable) */
const GAP_PX = 6;
const MARGIN_PX = 8;
const CARD_WIDTH_PX = 352; /* 22rem, the .card-peek width */

/** Below the link when it fits, else above; level with the link's start, kept inside the viewport (a phone: never wider than the screen). */
export function placeCard(anchor: DOMRect, size: { width: number; height: number }, view: { width: number; height: number }): Place {
  const width = Math.min(size.width, view.width - 2 * MARGIN_PX);
  const x = Math.max(MARGIN_PX, Math.min(anchor.left, view.width - width - MARGIN_PX));
  const below = anchor.bottom + GAP_PX;
  const y = below + size.height + MARGIN_PX <= view.height ? below : Math.max(MARGIN_PX, anchor.top - GAP_PX - size.height);
  return { x, y };
}

const canHover = () => typeof window.matchMedia !== "function" || window.matchMedia("(any-hover: hover)").matches;

let current: (() => void) | null = null; /* one card at a time */

export function useKeyCard(ticketKey: string) {
  const qc = useQueryClient();
  const [armed, setArmed] = useState(false); /* the delay is running or has passed */
  const [open, setOpen] = useState(false); /* the delay has passed: the card is shown */
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const anchor = useRef<HTMLElement | null>(null);
  const me = useRef<() => void>(() => undefined);
  const via = useRef<"pointer" | "focus">("pointer");
  const id = `key-card-${useId().replace(/:/g, "")}`;
  const grace = useRef<ReturnType<typeof setTimeout> | null>(null);
  const openNow = useRef(false);
  const close = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (grace.current) clearTimeout(grace.current);
    grace.current = null;
    if (current === me.current) current = null;
    setArmed(false);
    setOpen(false);
  }, []);
  /* The pointer left the link or the card: close soon, unless it arrives on the other one meanwhile (`keepOpen`). */
  const closeSoon = useCallback(() => {
    if (grace.current) clearTimeout(grace.current);
    grace.current = setTimeout(close, KEY_CARD_GRACE_MS);
  }, [close]);
  const keepOpen = useCallback(() => {
    if (grace.current) clearTimeout(grace.current);
    grace.current = null;
  }, []);
  const arm = useCallback((el: HTMLElement, how: "pointer" | "focus") => {
    keepOpen();
    if (timer.current) clearTimeout(timer.current);
    if (current && current !== me.current) current();
    current = me.current;
    anchor.current = el;
    via.current = how;
    setArmed(true);
    timer.current = setTimeout(() => setOpen(true), how === "focus" ? KEY_CARD_FOCUS_MS : KEY_CARD_HOVER_MS);
  }, [keepOpen]);
  useEffect(() => {
    me.current = close;
    return close;
  }, [close]);
  useEffect(() => {
    openNow.current = open;
  }, [open]);
  /* Opening is the moment to be sure the answer is current: one key, one request, only when the cached answer is older than 10 s. */
  useEffect(() => {
    if (open) void qc.fetchQuery({ queryKey: ticketKeyQuery(ticketKey), queryFn: () => loadTicketKey(ticketKey), staleTime: KEY_CARD_FRESH_MS }).catch(() => undefined);
  }, [open, qc, ticketKey]);
  useEffect(() => {
    if (!armed) return;
    /* Esc is taken in the CAPTURE phase and only while the card is shown: it closes the card and goes no further (inside the chat window the
       same key would close the whole chat). A scroll closes it only when the thing that scrolled holds the link. */
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (openNow.current) e.stopPropagation();
      close();
    };
    const onScroll = (e: Event) => {
      const target = e.target;
      if (!(target instanceof Node) || !anchor.current || !target.contains(anchor.current)) return;
      /* Keyboard focus scrolls the link into view: that scroll comes with the focus (a frame later, later still under load), so it must not
         cancel the card the focus just asked for. The delay starts again instead; a mouse pass-over still closes. */
      if (via.current === "focus" && anchor.current.matches(":focus")) arm(anchor.current, "focus");
      else close();
    };
    window.addEventListener("scroll", onScroll, { capture: true, passive: true });
    window.addEventListener("resize", close);
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("resize", close);
      window.removeEventListener("keydown", onKey, true);
    };
  }, [armed, close, arm]);
  const bind = {
    onPointerEnter: (e: PointerEvent<HTMLElement>) => {
      if (e.pointerType === "touch" || !canHover()) return;
      arm(e.currentTarget, "pointer");
    },
    onPointerLeave: closeSoon,
    onFocus: (e: FocusEvent<HTMLElement>) => {
      if (e.currentTarget.matches(":focus-visible")) arm(e.currentTarget, "focus"); // a click focuses too: that must not open a card
    },
    onBlur: close,
    "aria-describedby": open ? id : undefined,
  };
  const cardBind = { onPointerEnter: keepOpen, onPointerLeave: closeSoon };
  return { bind, cardBind, open, anchor, id };
}

export function KeyCard({ ticketKey, card }: { ticketKey: string; card: ReturnType<typeof useKeyCard> }) {
  const { t } = useT();
  const data = useQuery<TicketLookupItem | null>({ queryKey: ticketKeyQuery(ticketKey), queryFn: () => loadTicketKey(ticketKey), staleTime: KEY_CARD_FRESH_MS, retry: false, enabled: false });
  const item = data.data;
  const { ref, style } = usePlacedCard(card.open, card.anchor, placeCard, CARD_WIDTH_PX, item);
  if (!card.open || item === null) return null;
  return createPortal(
    <Card variant="peek" className="card-peek-hoverable" ref={ref} id={card.id} role="tooltip" data-testid="key-card" {...card.cardBind} style={style}>
      <Card.Body>
        <div className="key-card-head">
          <span className="key-card-key">{ticketKey}</span>
          {item ? <Chip.Status value={item.status} resolution={item.resolution} /> : null}
          {item ? <Chip.Priority value={item.priority} showLabel /> : null}
          {item?.archived ? <Chip>{t("ticket.key.archived")}</Chip> : null}
        </div>
        <p className="key-card-title">{item ? item.title : t("ticket.key.unavailable")}</p>
      </Card.Body>
    </Card>,
    document.body,
  );
}
