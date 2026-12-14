/* The drawing of one diagram text, for the viewer's block and the editor's preview (CL-122). It refuses a text over the limits before mermaid is
   fetched, draws through the lazy renderer, keeps each picture for the exact text and theme it was drawn from (a hash of the text), and draws again on
   a theme change. `lastGood` is the most recent picture that worked, for any text: the editor's preview may show it, dimmed and marked out of date,
   while a half-typed text does not draw; the viewer never uses it. */
import { useEffect, useRef, useState } from "react";
import { useT } from "../../i18n";
import { DiagramError, type DiagramErrorCode } from "./errors";
import { refuse } from "./limits";
import { loadRenderer } from "./loader";
import { diagramTheme, isDarkTheme, useThemeTick } from "./theme";

export type DrawState = { status: "drawing" } | { status: "drawn" } | { status: "failed"; message: string };

/* A short stable hash of the source (FNV-1a), so a picture is remembered for the exact text it was drawn from. */
function hashOf(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193);
  return `${(h >>> 0).toString(36)}.${text.length}`;
}

/* Literal keys, so the i18n check sees them all. */
const ERROR_TEXT = {
  tooLong: "diagram.error.tooLong", tooLarge: "diagram.error.tooLarge", settings: "diagram.error.settings", notSvg: "diagram.error.notSvg",
  noSize: "diagram.error.noSize", cancelled: "diagram.error.cancelled", unsafe: "diagram.error.unsafe",
} as const satisfies Record<DiagramErrorCode, string>;

export const asDataUrl = (svg: string) => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;

export interface Drawing {
  state: DrawState;
  /** The picture of this text in this theme, when there is one and the last drawing did not fail. */
  current: string | undefined;
  /** The other theme's picture of the same text, fading out while this theme's is drawn. */
  stale: string | undefined;
  /** The latest picture that worked, of whatever text. */
  lastGood: string | undefined;
}

/** `enabled` false holds the drawing back (a chat diagram that has not scrolled near yet); the cache is read either way. A new `attempt` draws again (after a failure). */
export function useDiagram(source: string, enabled = true, attempt = 0): Drawing {
  const { t } = useT();
  const tick = useThemeTick();
  const theme = isDarkTheme() ? "dark" : "light";
  const digest = hashOf(source);
  const keyOf = (th: string) => `${th}|${digest}`;
  const [state, setState] = useState<DrawState>({ status: "drawing" });
  const [pictures, setPictures] = useState<Record<string, string>>({});
  const [lastGood, setLastGood] = useState<string | undefined>(undefined);
  const known = useRef<Record<string, string>>({}); // the same pictures, for the effect

  useEffect(() => {
    const key = keyOf(theme);
    /* A text drawn before (an undo, a theme switched back): its picture is the answer, whatever happened since. */
    if (known.current[key]) {
      setState({ status: "drawn" });
      return;
    }
    if (!enabled) return;
    /* A new text starts clean: no error from the old one stays on show. */
    setState({ status: "drawing" });
    /* Too large: refused here, before mermaid is even fetched. */
    if (refuse(source)) {
      setState({ status: "failed", message: t("diagram.tooLarge") });
      return;
    }
    const abort = new AbortController();
    void (async () => {
      try {
        const { drawDiagram } = await loadRenderer();
        const { svg } = await drawDiagram(source, diagramTheme(), abort.signal);
        if (abort.signal.aborted) return;
        const url = asDataUrl(svg);
        known.current[key] = url;
        setPictures((p) => ({ ...p, [key]: url }));
        setLastGood(url);
        setState({ status: "drawn" });
      } catch (e) {
        if (!abort.signal.aborted) setState({ status: "failed", message: e instanceof DiagramError ? t(ERROR_TEXT[e.code]) : e instanceof Error ? e.message : String(e) });
      }
    })();
    return () => abort.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyOf is derived from digest and theme
  }, [source, theme, tick, t, enabled, attempt]);

  const failed = state.status === "failed";
  const current = failed ? undefined : pictures[keyOf(theme)];
  const stale = failed || current ? undefined : pictures[keyOf(theme === "dark" ? "light" : "dark")];
  return { state, current, stale, lastGood };
}
