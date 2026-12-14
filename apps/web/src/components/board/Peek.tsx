/* The board peek (CL-87): after a short hover (mouse or pen) or keyboard focus on a card, a floating Card (variant `peek`) shows
   the ticket's latest activity. Nothing is fetched before the delay has passed, and only for the ticket that is still under the
   pointer or focus: leaving cancels the requests still running (cancelQueries aborts the signal `api.get` passed to fetch). Not on touch.
   Esc, a scroll or resize (also while the delay runs), a drag and the quick-action menu close it (the menu's own pointer handlers
   stay untouched). One peek at a time. The card is `role="tooltip"` and the board card points at it with aria-describedby. */
import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState, type FocusEvent, type PointerEvent } from "react";
import { createPortal } from "react-dom";
import { useT } from "../../i18n";
import { Card } from "../primitives";
import { usePlacedCard, type Place } from "../primitives/usePlacedCard";
import { LatestItem } from "../ticket/LatestItem";
import { latestKeys, useLatestActivity } from "../../api/tickets";
import type { TicketCard } from "../../api/types";

export const PEEK_DELAY_MS = 400;
const GAP_PX = 8;
const MARGIN_PX = 8;
const PEEK_WIDTH_PX = 352; /* 22rem, the .card-peek width */

/** Beside the card (right, else left), level with its top, kept inside the viewport. */
export function placePeek(anchor: DOMRect, size: { width: number; height: number }, view: { width: number; height: number }): Place {
  const rightFits = anchor.right + GAP_PX + size.width + MARGIN_PX <= view.width;
  const leftFits = anchor.left - GAP_PX - size.width >= MARGIN_PX;
  const x = rightFits ? anchor.right + GAP_PX : leftFits ? anchor.left - GAP_PX - size.width : Math.max(MARGIN_PX, Math.min(anchor.left, view.width - size.width - MARGIN_PX));
  /* Under the card when there is no room beside it at all (a phone): below, else above. */
  const beside = rightFits || leftFits;
  const below = anchor.bottom + GAP_PX;
  const y = beside ? anchor.top : below + size.height + MARGIN_PX <= view.height ? below : Math.max(MARGIN_PX, anchor.top - GAP_PX - size.height);
  return { x, y: Math.max(MARGIN_PX, Math.min(y, view.height - size.height - MARGIN_PX)) };
}

/* Any pointer that can hover (a mouse beside a touch screen counts); a touch pointer is refused by `pointerType`. */
const canHover = () => typeof window.matchMedia !== "function" || window.matchMedia("(any-hover: hover)").matches;

/* One peek at a time: opening (arming) one closes the other. */
let current: (() => void) | null = null;

export function usePeek(card: TicketCard) {
  const qc = useQueryClient();
  const [live, setLive] = useState(false); /* armed: the delay is running or has passed */
  const [armed, setArmed] = useState(false); /* the delay has passed: requests may start */
  const armedNow = useRef(false);
  const via = useRef<"pointer" | "focus">("pointer");
  const me = useRef<() => void>(() => undefined); /* this hook's own close, the identity of its claim on `current` */
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const anchor = useRef<HTMLElement | null>(null);
  const key = card.key;
  const close = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    if (current === me.current) current = null;
    setLive(false);
    /* Leaving after the delay: the requests still running are cancelled (their abort signal is the one fetch got). */
    if (armedNow.current) for (const k of [latestKeys.progress(key), latestKeys.history(key), latestKeys.comment(key)]) void qc.cancelQueries({ queryKey: k, exact: true });
    armedNow.current = false;
    setArmed(false);
  }, [qc, key]);
  const arm = useCallback(
    (el: HTMLElement, how: "pointer" | "focus") => {
      if (timer.current) clearTimeout(timer.current);
      if (current && current !== me.current) current();
      current = me.current;
      anchor.current = el;
      via.current = how;
      setLive(true);
      timer.current = setTimeout(() => {
        armedNow.current = true;
        setArmed(true);
      }, PEEK_DELAY_MS);
    },
    [],
  );
  /* A scroll moves the cards: with the mouse that is a pass-over, so it closes; with the keyboard the focused card was probably
     scrolled into view, so the delay starts again (and what was running is cancelled). */
  const onScroll = useCallback(() => {
    const el = anchor.current;
    if (via.current === "focus" && el?.matches(":focus")) {
      close();
      arm(el, "focus");
    } else close();
  }, [close, arm]);
  useEffect(() => {
    me.current = close;
    return close;
  }, [close]);
  /* A scroll or a resize moves the card from under the peek (or the pointer onto another card): close, also while the delay
     runs, so a scroll never starts a request. Esc closes wherever the focus is (a hovering mouse has none on the card); the key is
     not consumed, it still cancels a lift. */
  useEffect(() => {
    if (!live) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    window.addEventListener("scroll", onScroll, { capture: true, passive: true });
    window.addEventListener("resize", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("resize", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [live, close, onScroll]);

  const data = useLatestActivity(card.key, card.id, card.commentCount, armed);
  const shown = armed && !data.pending && !data.failed;
  const bind = {
    onPointerEnter: (e: PointerEvent<HTMLElement>) => {
      if (e.pointerType === "touch" || !canHover()) return;
      arm(e.currentTarget, "pointer");
    },
    onPointerLeave: close,
    onFocus: (e: FocusEvent<HTMLElement>) => {
      /* Keyboard focus only: a click focuses the card too, and must not open a peek. */
      if (e.currentTarget.matches(":focus-visible")) arm(e.currentTarget, "focus");
    },
    onBlur: close,
  };
  return { bind, close, shown, latest: data.latest, anchor, id: `${card.id}-peek` };
}

export function CardPeek({ card, peek }: { card: TicketCard; peek: ReturnType<typeof usePeek> }) {
  const { t } = useT();
  const { ref, style } = usePlacedCard(peek.shown, peek.anchor, placePeek, PEEK_WIDTH_PX, peek.latest);
  if (!peek.shown) return null;
  return createPortal(
    <Card
      variant="peek"
      ref={ref}
      id={peek.id}
      role="tooltip"
      data-testid="card-peek"
      style={style}
    >
      <Card.Body>{peek.latest ? <LatestItem latest={peek.latest} ticketKey={card.key} /> : <p className="muted">{t("ticket.latest.none")}</p>}</Card.Body>
    </Card>,
    document.body,
  );
}
