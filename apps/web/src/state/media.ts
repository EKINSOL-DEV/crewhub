/* A CSS media query as a React value (kit.css breakpoints), following the window. */
import { useSyncExternalStore } from "react";

export function useMedia(query: string): boolean {
  return useSyncExternalStore(
    (cb) => {
      const mq = window.matchMedia?.(query);
      mq?.addEventListener("change", cb);
      return () => mq?.removeEventListener("change", cb);
    },
    () => window.matchMedia?.(query).matches ?? false,
    () => false,
  );
}

/* CL-520: below this width the side menu folds by itself to its icon rail and opens again when wider. The rail goes down to the phone shell's width. */
export const FOLD = "(max-width: 63.9375rem)";
/* The phone breakpoint of kit.css. */
export const PHONE = "(max-width: 559px)";
/* CL-474: under 40rem the app is the phone shell (src/mobile); from 40rem up nothing changes. */
export const MOBILE = "(max-width: 39.9375rem)";
