import { timeoutManager } from "@tanstack/react-query";
import { inApp } from "./appBridge";

/** In view, while the person works in another window. */
export const onlyInView = () => !inApp() && !document.hidden && !document.hasFocus();

/* CL-924: only the window a person works in keeps the ordinary pace. In one that is only in view the periodic reads
   rest, and `events.tsx` reads them more slowly. The library makes an interval for periodic reads and for nothing else;
   its own idea of focus stays as it is, so a read that failed is tried again and a page opened behind another window
   loads. Before the first client: a timer is cleared where it was made. */
timeoutManager.setTimeoutProvider({
  setTimeout: (run, ms) => setTimeout(run, ms),
  clearTimeout: (id: ReturnType<typeof setTimeout> | undefined) => clearTimeout(id),
  setInterval: (run, ms) => setInterval(() => { if (!onlyInView()) run(); }, ms),
  clearInterval: (id: ReturnType<typeof setTimeout> | undefined) => clearInterval(id),
});
