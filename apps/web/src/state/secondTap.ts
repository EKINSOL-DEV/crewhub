/* A double tap must not press what comes in the place of the button. On a phone a sheet opens from below, often under the finger that opened it: "Move" on the board moved the
   ticket. So a tap does nothing when it comes right after another one, on the same place, and the button of the first is no longer there: for every control of a sheet that opens,
   and after a button of a sheet, whatever comes in its place.
   As long as the first button still stands there, everything beside it is immediate, however close; so is a tap somewhere else, and the keyboard. */
import { useEffect } from "react";

const SHEET = ".sheet-dialog";
/** After these, whatever comes in their place. After any other button only the controls of a sheet. */
const FROM = ".sheet-dialog :is(button, a)";
const CONTROL = "button, a, input, select, textarea, summary, label, [role='button'], [contenteditable='true']";
/** Counted from the first frame after the first tap: only then can anybody see the new button. Before that frame every tap is a second one, however slow the page. */
export const SECOND_MS = 800;
const NEAR_PX = 24;

export function useSecondTap() {
  useEffect(() => {
    let first: { x: number; y: number; seen?: number; on: Element; from: boolean } | null = null;
    const isSecond = (e: MouseEvent, control: Element) =>
      first !== null && control !== first.on && (first.seen === undefined || e.timeStamp - first.seen < SECOND_MS) && Math.hypot(e.clientX - first.x, e.clientY - first.y) <= NEAR_PX &&
      (first.from || control.closest(SHEET) !== null) &&
      !first.on.contains(document.elementFromPoint(first.x, first.y));
    const press = (e: MouseEvent) => {
      if (e.type === "click" && e.detail === 0) return; // the keyboard, or a program
      const control = e.target instanceof Element ? e.target.closest(CONTROL) : null;
      if (control && isSecond(e, control)) {
        e.preventDefault();
        e.stopPropagation(); // `first` stays as it was: an honest try after it is not refused again and again
      } else if (e.type === "click") {
        // Asked now: a button that is taken out has no sheet above it any more. A tap beside a sheet falls on the sheet itself.
        const on = control ?? (e.target instanceof Element ? e.target.closest(SHEET) : null);
        const tap: typeof first = on && { x: e.clientX, y: e.clientY, on, from: on.matches(`${FROM}, ${SHEET}`) };
        first = tap;
        if (tap) requestAnimationFrame(() => (tap.seen = performance.now()));
      }
    };
    document.addEventListener("mousedown", press, true); // the focus too: a field would open the keyboard
    document.addEventListener("click", press, true);
    return () => {
      document.removeEventListener("mousedown", press, true);
      document.removeEventListener("click", press, true);
    };
  }, []);
}
