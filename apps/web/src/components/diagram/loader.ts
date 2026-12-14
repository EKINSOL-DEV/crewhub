/* The only door to mermaid: a dynamic import, so the library is a chunk of its own and loads when a diagram is first drawn. A chunk that does not
   arrive (a hung fetch) ends in the same "took too long" error as a slow drawing, not in "Drawing…" for ever. */
import { DRAW_TIMEOUT_MS, withTimeout } from "./errors";

export const loadRenderer = () => withTimeout(() => import("./render"), DRAW_TIMEOUT_MS);
