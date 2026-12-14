/* The reasons a diagram is not drawn that this app itself gives (as opposed to mermaid's own parse errors, which are shown as they come). Shared by the
   lazy renderer and the hook, so it must not import mermaid. The `message` is the English text for logs and tests; the screen says it through i18n by `code`. */
export type DiagramErrorCode = "tooLong" | "tooLarge" | "settings" | "notSvg" | "noSize" | "cancelled" | "unsafe";

export class DiagramError extends Error {
  readonly code: DiagramErrorCode;
  constructor(code: DiagramErrorCode, message: string) {
    super(message);
    this.name = "DiagramError";
    this.code = code;
  }
}

/** The most one drawing (or the fetch of the renderer) may take. */
export const DRAW_TIMEOUT_MS = 5000;
export const TOOK_TOO_LONG = "Drawing took too long (over 5 seconds).";

/** Rejects with the "took too long" error after `ms`; the job itself cannot be cancelled, its result is dropped. */
export function withTimeout<T>(job: () => Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new DiagramError("tooLong", TOOK_TOO_LONG)), ms);
    job().then(
      (v) => { clearTimeout(timer); resolve(v); },
      (e) => { clearTimeout(timer); reject(e); },
    );
  });
}
