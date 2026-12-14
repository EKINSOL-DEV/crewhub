/* A ```mermaid code block drawn as a diagram (CL-122 M1): a Card of the variant `diagram` with a "Show source" toggle. While it draws the card
   holds a status line (no source, so nothing jumps when the picture arrives); if it cannot be drawn, or the text is refused as too large, it
   shows the source and one error line, never an empty block. The picture is an <img> with a data: URL (see ./render.ts), shown WHOLE: it scales down to
   the width of its place and to a sane height (never cut off, CL-252), and "View the diagram full screen" opens it in the lightbox with zoom and pan. It is coloured from the tokens for the current theme, kept per theme,
   and drawn again when the theme changes (the old colours fade out first). */
import { createContext, useContext, useEffect, useId, useRef, useState } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Lightbox, saveFile, useReturnFocus } from "../Lightbox";
import { Button, Card } from "../primitives";
import { accessibleText, refuse } from "./limits";
import { asDataUrl as dataUrl, useDiagram } from "./useDiagram";

export const asDataUrl = dataUrl;

/** How many diagrams of one message draw on their own in the chat; the rest wait behind a "Show diagram" Button. */
export const AUTO_DRAWN_PER_MESSAGE = 3;
/** Shared by the diagrams of one rendered message (the chat passes one per message through `RichView compact`). */
export class DiagramBudget {
  private used = 0;
  take(): boolean {
    if (this.used >= AUTO_DRAWN_PER_MESSAGE) return false;
    this.used += 1;
    return true;
  }
}
export const DiagramBudgetContext = createContext<DiagramBudget | null>(null);

const wantsLessData = () => window.matchMedia?.("(prefers-reduced-data: reduce)").matches ?? false;

/* A chat diagram is drawn when it scrolls within one screen of the viewport, in a visible tab, the budget of its message allowing: until then
   (or without those) it is "idle" and the Button draws it. The draw is kept once started. */
function useWhenNear(compact: boolean) {
  const budget = useContext(DiagramBudgetContext);
  const ref = useRef<HTMLElement>(null);
  const [go, setGo] = useState(!compact);
  const [near, setNear] = useState(false);
  useEffect(() => {
    if (!compact || go) return;
    const el = ref.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver(([entry]) => setNear(entry.isIntersecting), { rootMargin: "100% 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [compact, go]);
  useEffect(() => {
    if (go || !near || wantsLessData()) return;
    const start = () => {
      if (document.hidden) return;
      document.removeEventListener("visibilitychange", start);
      if (budget ? budget.take() : true) setGo(true);
    };
    start();
    document.addEventListener("visibilitychange", start);
    return () => document.removeEventListener("visibilitychange", start);
  }, [near, go, budget]);
  return { ref, go, draw: () => setGo(true) };
}

export function MermaidBlock({ source, compact = false }: { source: string; compact?: boolean }) {
  const { t } = useT();
  const titleId = useId();
  const sourceId = useId();
  const { ref, go, draw } = useWhenNear(compact);
  const [attempt, setAttempt] = useState(0);
  const { state, current, stale } = useDiagram(source, go, attempt);
  const [showSource, setShowSource] = useState(false);
  const [large, setLarge] = useState(false);
  const opener = useReturnFocus(large);
  /* The picture of this text in this theme if there is one; the other theme's picture of the SAME text only fades out while the new one is drawn.
     A picture of an earlier text is never shown, and none is shown once a drawing has failed: the error is the answer then. */
  const failed = state.status === "failed";
  const { title, descr } = accessibleText(source);
  const alt = [title, descr].filter(Boolean).join(". ") || t("diagram.alt");
  const sourceShown = showSource || failed;
  const canToggle = state.status === "drawn" && current !== undefined;
  const idle = !go && !current && !stale;
  const picture = current ?? stale;
  const download = () => saveFile(current, "diagram.svg");
  return (
    <Card as="figure" variant="diagram" className={compact ? "card-diagram-compact" : undefined} ref={ref} aria-labelledby={titleId} data-testid="diagram" data-state={failed ? "failed" : idle ? "idle" : current ? "drawn" : "drawing"}>
      {/* The card header's parts without its heading: a diagram sits at any depth of a description, and a heading here would skip levels. */}
      <Card.Header heading="none" as="div" title={t("diagram.title")} titleId={titleId} action={<>
        {current ? (
          <span className="diagram-actions">
            <Button size="sm" variant="ghost" iconOnly icon={<Icon name="download" />} aria-label={t("diagram.download")} onClick={download} />
            <Button ref={opener} size="sm" variant="ghost" iconOnly icon={<Icon name="maximize" />} aria-label={t("diagram.viewLarge")} onClick={() => setLarge(true)} />
          </span>
        ) : null}
        {canToggle ? (
          <Button size="sm" variant="ghost" expanded={showSource} aria-controls={sourceId} onClick={() => setShowSource((v) => !v)}>
            {showSource ? t("diagram.hideSource") : t("diagram.showSource")}
          </Button>
        ) : null}
      </>} />
      <Card.Body>
        {current || stale ? (
          <div className="diagram-scroll" tabIndex={0} role="group" aria-labelledby={titleId}>
            <img className="diagram-image" src={current ?? stale} alt={alt} data-stale={current ? undefined : ""} />
          </div>
        ) : null}
        {idle ? <p className="diagram-idle"><Button size="sm" onClick={draw}>{t("diagram.show")}</Button></p> : null}
        {!failed && !idle && !current && !stale ? <p className="diagram-drawing muted text-sm" role="status">{t("diagram.drawing")}</p> : null}
        {state.status === "failed" ? <p className="diagram-error" role="status">{t("diagram.failed", { reason: state.message.split("\n")[0].slice(0, 200) })}</p> : null}
        {compact && failed && !refuse(source) ? <p className="diagram-idle"><Button size="sm" onClick={() => setAttempt((n) => n + 1)}>{t("diagram.retry")}</Button></p> : null}
        {sourceShown ? (
          <pre id={sourceId} className="diagram-source" tabIndex={0}>
            <code>{source}</code>
          </pre>
        ) : null}
      </Card.Body>
      {large && picture ? <Lightbox title={t("diagram.largeTitle")} src={picture} alt={alt} imgClass="diagram-image" downloadLabel={t("diagram.download")} downloadName="diagram.svg" closeLabel={t("diagram.closeLarge")} onClose={() => setLarge(false)} zoom={{ in: t("diagram.zoomIn"), out: t("diagram.zoomOut"), fit: t("diagram.zoomFit"), hint: t("diagram.zoomHint"), level: (percent) => t("diagram.zoomLevel", { percent }) }} /> : null}
    </Card>
  );
}
