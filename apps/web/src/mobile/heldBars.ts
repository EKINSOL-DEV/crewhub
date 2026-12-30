/* CL-960: while somebody types on a phone, the bars go out of the way (mobile.css). A press outside the field takes the focus away, and the bars would come back between
   the press and the release: the button moves from under the finger and the tap does nothing. So a press that begins while somebody types holds the bars where they are
   until the tap has landed. Only that press: without one, the rule in mobile.css follows the focus by itself. */
import { useEffect, type RefObject } from "react";

const FIELD = 'textarea, [contenteditable="true"], input:not([type="checkbox"], [type="radio"], [type="button"], [type="submit"])';
/** A press that ends without a click (a drag, a disabled button) lets go after this. */
export const HOLD_MS = 400;

/** `bar`: the menu-bar, a child of the phone's shell, which carries the attribute. */
export function useHeldBars(bar: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const shell = bar.current?.parentElement;
    if (!shell) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const release = () => {
      clearTimeout(timer);
      shell.removeAttribute("data-bars-held");
    };
    const releaseAfter = (ms: number) => {
      clearTimeout(timer);
      timer = setTimeout(release, ms);
    };
    const down = () => {
      clearTimeout(timer);
      const at = document.activeElement;
      if (at?.matches(FIELD) && shell.querySelector(":scope > .main")?.contains(at)) shell.setAttribute("data-bars-held", "");
    };
    const up = () => releaseAfter(HOLD_MS);
    const click = () => releaseAfter(0); // after the click's own handlers
    document.addEventListener("pointerdown", down, true);
    document.addEventListener("pointerup", up, true);
    document.addEventListener("pointercancel", release, true);
    document.addEventListener("click", click, true);
    return () => {
      release();
      document.removeEventListener("pointerdown", down, true);
      document.removeEventListener("pointerup", up, true);
      document.removeEventListener("pointercancel", release, true);
      document.removeEventListener("click", click, true);
    };
  }, [bar]);
}
