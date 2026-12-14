/* The size of the chat window (CL-178): what it may be, what is remembered, and the steps the handle and the Menu take. Pure, so the clamp and the
   storage are tested without a browser. The size is in px, remembered per person in this browser (a pc) under one key for every agent's chat; a
   saved value is never trusted (not a pair of numbers, or out of range: ignored or clamped), and every storage access is guarded. */
export interface Size {
  w: number;
  h: number;
}

/** 20 by 18 rem at the root font size of 16 px: the kit's floor of `.card-chat[data-sized]`. */
export const MIN_SIZE: Size = { w: 320, h: 288 };
export const STEP = 16;
export const BIG_STEP = 64;

export const sizeKey = (userId: string) => `crewhub.chat-size.${userId}`;

/** What fits on the screen: the window is anchored bottom right, above the dock (`dockHeight`, the bottom-centre bar), so it can
    be as wide as the viewport minus its side margins (the kit's own `100vw - 2 * space-3`) and as tall as what is left above them. */
export function limits(viewport: Size, dockHeight: number, rem = 16): { min: Size; max: Size } {
  const max: Size = {
    w: viewport.w - 2 * 0.75 * rem,
    h: viewport.h - dockHeight - 0.75 * rem - 2 * rem - rem,
  };
  return { min: { w: Math.min(MIN_SIZE.w, max.w), h: Math.min(MIN_SIZE.h, max.h) }, max: { w: Math.max(max.w, MIN_SIZE.w), h: Math.max(max.h, MIN_SIZE.h) } };
}

const within = (n: number, lo: number, hi: number) => Math.round(Math.min(hi, Math.max(lo, n)));

export function clampSize(size: Size, lim: { min: Size; max: Size }): Size {
  return { w: within(size.w, lim.min.w, lim.max.w), h: within(size.h, lim.min.h, lim.max.h) };
}

/** The saved size, or null: anything that is not `{ v: 1, w, h }` with two finite positive numbers is ignored. */
export function readSize(key: string): Size | null {
  try {
    const saved = JSON.parse(localStorage.getItem(key) ?? "null") as { v?: unknown; w?: unknown; h?: unknown } | null;
    if (!saved || saved.v !== 1) return null;
    const { w, h } = saved;
    return typeof w === "number" && typeof h === "number" && Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0 ? { w, h } : null;
  } catch {
    return null;
  }
}

/** Saves the size, or forgets it (null). Without storage the window simply keeps its default next time. */
export function writeSize(key: string, size: Size | null): void {
  try {
    if (size) localStorage.setItem(key, JSON.stringify({ v: 1, w: Math.round(size.w), h: Math.round(size.h) }));
    else localStorage.removeItem(key);
  } catch {
    /* private window, blocked storage: nothing to remember */
  }
}
