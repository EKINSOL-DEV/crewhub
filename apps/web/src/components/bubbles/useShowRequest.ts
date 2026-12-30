/* CL-958: brings the card of one request into view in its chat, once, with the focus on its text. It presses nothing. */
import { useEffect, useRef, type RefObject } from "react";

/** `wanted` is a new object for every click, so the same request can be asked for again. The card can come a moment after the chat opened. */
export function useShowRequest(body: RefObject<HTMLElement | null>, wanted: { requestId: string } | null, loading: boolean) {
  const shown = useRef<object | null>(null);
  useEffect(() => {
    if (!wanted || loading || shown.current === wanted) return;
    const card = [...(body.current?.querySelectorAll<HTMLElement>("[data-request]") ?? [])].find((el) => el.dataset.request === wanted.requestId);
    if (!card) return;
    shown.current = wanted;
    card.scrollIntoView?.({ block: "start" });
    card.focus({ preventScroll: true });
  }); // after every render, until the card is there
}
