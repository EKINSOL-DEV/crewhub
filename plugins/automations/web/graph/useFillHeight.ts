/* The Automations graph fills the window (CL-518 S3): from where its wrapper starts down to the bottom of the window, less the room the page keeps under its last
   line for the chat dock (the `.main` padding-bottom of the kit), never under `MIN_PX`. The top is measured, so a banner or a taller header above it moves the
   canvas, never the other way round. The height goes to the wrapper as `--graph-h` (graph.css reads it). */
import { type RefObject, useLayoutEffect } from "@crewhub/plugin-sdk/pages";

const MIN_PX = 384; // 24 rem at the root font size of 16 px: a short window scrolls instead of squeezing the canvas

export function useFillHeight(ref: RefObject<HTMLElement | null>, on: boolean) {
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !on) return;
    const apply = () => {
      const main = el.closest(".main");
      const reserve = main ? parseFloat(getComputedStyle(main).paddingBottom) || 0 : 0;
      const free = window.innerHeight - el.getBoundingClientRect().top - reserve;
      el.style.setProperty("--graph-h", `${Math.max(MIN_PX, Math.floor(free))}px`);
    };
    apply();
    window.addEventListener("resize", apply);
    const observer = new ResizeObserver(apply); // a banner or a header above that changes height
    observer.observe(document.body);
    return () => {
      window.removeEventListener("resize", apply);
      observer.disconnect();
      el.style.removeProperty("--graph-h");
    };
  }, [ref, on]);
}
