/* The chat window's size as state (CL-178): remembered per person in this browser, re-clamped to the screen on every read and every resize (what
   is saved is kept as it was: a window that was too big for a small screen is as it was left when the screen is big again). */
import { useEffect, useState } from "react";
import { clampSize, limits, readSize, sizeKey, writeSize, type Size } from "./chatSize";

export function useChatSize(userId: string, dockHeight: number, enabled: boolean) {
  const key = sizeKey(userId);
  const [saved, setSaved] = useState<Size | null>(() => (enabled ? readSize(key) : null));
  const [viewport, setViewport] = useState<Size>(() => ({ w: window.innerWidth, h: window.innerHeight }));
  useEffect(() => {
    const fit = () => setViewport({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, []);
  const lim = limits(viewport, dockHeight);
  const size = enabled && saved ? clampSize(saved, lim) : null;
  /** `commit` false while a drag is going on: the size follows the pointer and is saved when it lets go. */
  const set = (next: Size, commit = true): Size => {
    const clamped = clampSize(next, lim);
    setSaved(clamped);
    if (commit) writeSize(key, clamped);
    return clamped;
  };
  const reset = () => {
    setSaved(null);
    writeSize(key, null);
  };
  return { size, lim, set, reset };
}
