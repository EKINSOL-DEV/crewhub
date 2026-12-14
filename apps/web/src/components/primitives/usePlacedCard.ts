/* CL-687 step 3: the PLACING of a floating peek card, written twice (the board's peek and a ticket key's card): the card's ref, the measured place, and the inline style (hidden until it is placed).
   It measures the card and its anchor in a layout effect, asks the caller's `place` function where to put it, and hands back the CSS variables `.card-peek` reads. The hooks that decide WHEN a card
   opens (delays, Escape, scroll, one-at-a-time) and each card's own place function stay with their file. `dep` is what makes the card's size change while it is open (its content). */
import { useLayoutEffect, useRef, useState, type CSSProperties } from "react";

export type Place = { x: number; y: number };
type Size = { width: number; height: number };

export function usePlacedCard(shown: boolean, anchor: { current: HTMLElement | null }, place: (anchor: DOMRect, size: Size, view: Size) => Place, fallbackWidth: number, dep: unknown) {
  const ref = useRef<HTMLDivElement>(null);
  const [at, setAt] = useState<Place | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    const from = anchor.current;
    if (!shown || !el || !from) return setAt(null);
    const box = el.getBoundingClientRect();
    setAt(place(from.getBoundingClientRect(), { width: box.width || fallbackWidth, height: box.height }, { width: document.documentElement.clientWidth, height: window.innerHeight }));
  }, [shown, dep, anchor]); /* `place` and `fallbackWidth` are the caller's module constants */
  const style: CSSProperties = at ? ({ "--peek-x": `${at.x}px`, "--peek-y": `${at.y}px` } as CSSProperties) : { visibility: "hidden" };
  return { ref, style };
}
