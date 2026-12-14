/* The resize handle of the chat window (CL-178): the Button variant `btn-grip` on the Card's top-left corner (the window is anchored bottom right,
   so it grows up and to the left). A real button, so the keyboard has it too: ← and ↑ grow the window, → and ↓ shrink it (the handle is on the
   edge that moves; 16 px a step, 64 with Shift), Home is the smallest, End the largest, Backspace or Delete the default size again. A pointer drags it
   (pointer capture, so it keeps the drag outside the handle); a double click is the default size. The size is saved when the pointer lets go. */
import { useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button } from "../primitives";
import { BIG_STEP, STEP, type Size } from "./chatSize";

interface Props {
  /** The window as it is now (measured), for a first step or drag from the default size. */
  measure: () => Size;
  limits: { min: Size; max: Size };
  /** Sets the size and returns the one that was really set (clamped to the screen): the handle keeps and says that, never what was asked for. */
  onSize: (next: Size, commit: boolean) => Size;
  onReset: () => void;
  onDragging: (dragging: boolean) => void;
  /** Says the size in words (a polite live region): after a keyboard step or a drop; at the smallest and the largest it says that. */
  onSaid: (size: Size | null, edge?: "smallest" | "largest") => void;
}

export function ChatGrip({ measure, limits, onSize, onReset, onDragging, onSaid }: Props) {
  const { t } = useT();
  const hint = useId();
  const drag = useRef<{ x: number; y: number; from: Size; last: Size; pointer: number } | null>(null);
  const current = useRef<Size | null>(null);
  const [dragging, setDragging] = useState(false);
  const edge = (size: Size) => (size.w <= limits.min.w && size.h <= limits.min.h ? "smallest" : size.w >= limits.max.w && size.h >= limits.max.h ? "largest" : undefined);

  const onPointerDown = (e: PointerEvent<HTMLButtonElement>) => {
    if (e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    const from = measure();
    drag.current = { x: e.clientX, y: e.clientY, from, last: from, pointer: e.pointerId };
    setDragging(true);
    onDragging(true);
  };
  const onPointerMove = (e: PointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    if (!d) return;
    d.last = onSize({ w: d.from.w + (d.x - e.clientX), h: d.from.h + (d.y - e.clientY) }, false);
  };
  /* Ends a drag where it is (the pointer let go, was cancelled, or Enter/Escape was pressed): the size that was really reached is saved. */
  const finish = (target: HTMLButtonElement) => {
    const d = drag.current;
    if (!d) return;
    drag.current = null;
    if (target.hasPointerCapture(d.pointer)) target.releasePointerCapture(d.pointer);
    const size = onSize(d.last, true);
    current.current = size;
    setDragging(false);
    onDragging(false);
    onSaid(size, edge(size));
  };
  const apply = (next: Size) => {
    const size = onSize(next, true);
    current.current = size; // what was really set, so a press past the limit does not pile up
    onSaid(size, edge(size));
  };
  const step = (dw: number, dh: number) => {
    const from = current.current ?? measure();
    apply({ w: from.w + dw, h: from.h + dh });
  };
  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>) => {
    /* Enter or Escape while a drag is on ends it, and Escape then does not reach the Card (it would close the chat mid-drag). */
    if ((e.key === "Escape" || e.key === "Enter") && drag.current) {
      e.preventDefault();
      e.stopPropagation();
      finish(e.currentTarget);
      return;
    }
    const n = e.shiftKey ? BIG_STEP : STEP;
    const moves: Record<string, () => void> = {
      ArrowLeft: () => step(n, 0),
      ArrowRight: () => step(-n, 0),
      ArrowUp: () => step(0, n),
      ArrowDown: () => step(0, -n),
      Home: () => apply(limits.min),
      End: () => apply(limits.max),
      Backspace: () => { current.current = null; onReset(); onSaid(null); },
      Delete: () => { current.current = null; onReset(); onSaid(null); },
    };
    const run = moves[e.key];
    if (!run || e.ctrlKey || e.metaKey || e.altKey) return;
    e.preventDefault();
    run();
  };
  return (
    <>
      <Button
        variant="ghost"
        size="sm"
        iconOnly
        grip
        aria-label={t("agents.bubbles.resize")}
        aria-describedby={hint}
        icon={<Icon name="grip" />}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        data-dragging={dragging ? "" : undefined}
        onPointerUp={(e) => finish(e.currentTarget)}
        onPointerCancel={(e) => finish(e.currentTarget)}
        onBlur={() => { current.current = null; }}
        onDoubleClick={() => { onReset(); onSaid(null); }}
        onKeyDown={onKeyDown}
      />
      <span id={hint} className="sr-only">{t("agents.bubbles.resizeKeys")}</span>
    </>
  );
}
