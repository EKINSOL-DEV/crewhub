/* The live preview under the editor (CL-122 M2): the Card variant `diagram`, for the mermaid block the caret is in. It is the viewer's drawing
   (`useDiagram`: the same limits, strict settings, lazy renderer and per-theme pictures) behind a 400 ms debounce, so a keystroke never starts a drawing
   by itself. A half-typed text rarely draws: then the last picture that worked stays, dimmed, under one line that says "Out of date: <error>", and a
   polite live region says the same once, when the drawing settles. A correct drawing replaces both. The panel never takes the focus; "Hide preview"
   folds it to its header and is remembered in this browser. */
import { useEffect, useId, useState } from "react";
import { useT } from "../../i18n";
import { Button, Card } from "../primitives";
import { accessibleText } from "./limits";
import { useDiagram } from "./useDiagram";

export const PREVIEW_DEBOUNCE_MS = 400;
const HIDDEN_KEY = "crewhub.editor.diagram-preview";

function readHidden(): boolean {
  try {
    return localStorage.getItem(HIDDEN_KEY) === "hidden";
  } catch {
    return false;
  }
}

function useDebounced<T>(value: T, ms: number): T {
  const [shown, setShown] = useState(value);
  useEffect(() => {
    const id = setTimeout(() => setShown(value), ms);
    return () => clearTimeout(id);
  }, [value, ms]);
  return shown;
}

export function DiagramPreview({ source }: { source: string }) {
  const { t } = useT();
  const titleId = useId();
  const bodyId = useId();
  const settled = useDebounced(source, PREVIEW_DEBOUNCE_MS);
  const { state, current, stale, lastGood } = useDiagram(settled);
  const [hidden, setHidden] = useState(readHidden);
  const [said, setSaid] = useState("");
  const typing = settled !== source; // the text moved on and has not been drawn yet
  const failed = state.status === "failed";
  const drawing = state.status === "drawing";
  /* While the text does not draw (typing, drawing, or an error) the last picture that worked stays, dimmed and marked out of date. */
  const picture = failed || typing || drawing ? lastGood : (current ?? stale);
  const dimmed = picture !== undefined && (failed || typing || drawing || picture !== current);
  const reason = failed ? state.message.split("\n")[0].slice(0, 200) : "";
  const { title, descr } = accessibleText(settled);
  const altBase = [title, descr].filter(Boolean).join(". ") || t("diagram.alt");
  const stalePicture = picture !== undefined && (failed || typing || drawing);
  const alt = stalePicture ? t("diagram.altOutOfDate", { alt: altBase }) : altBase;

  /* One line for a screen reader, when the drawing has settled (never per keystroke): drawn, or out of date and why. */
  useEffect(() => {
    if (typing) return;
    if (state.status === "drawing") setSaid(""); // a new text: the old line is gone, and a new one will be said when it settles
    else if (state.status === "drawn") setSaid(t("diagram.previewDrawn"));
    else if (state.status === "failed") setSaid(t("diagram.outOfDate", { reason: state.message.split("\n")[0].slice(0, 200) }));
  }, [typing, state, t]);

  const toggle = () => {
    const next = !hidden;
    setHidden(next);
    try {
      if (next) localStorage.setItem(HIDDEN_KEY, "hidden");
      else localStorage.removeItem(HIDDEN_KEY);
    } catch {
      /* storage refused: it lasts until the page is left */
    }
  };
  return (
    <Card as="section" variant="diagram" aria-labelledby={titleId} data-testid="diagram-preview" data-state={failed ? "failed" : typing || !current ? "drawing" : "drawn"}>
      <Card.Header heading="none" as="header" title={t("diagram.previewTitle")} titleId={titleId} action={<>
        {/* mousedown would move the caret out of the code block, and the panel with it */}
        <Button size="sm" variant="ghost" expanded={!hidden} aria-controls={bodyId} onMouseDown={(e) => e.preventDefault()} onClick={toggle}>
          {hidden ? t("diagram.showPreview") : t("diagram.hidePreview")}
        </Button>
      </>} />
      {hidden ? null : (
        <Card.Body id={bodyId}>
          {failed ? <p className="diagram-error" data-testid="preview-out-of-date">{t("diagram.outOfDate", { reason })}</p> : null}
          {picture ? (
            <div className="diagram-scroll" tabIndex={0} role="group" aria-labelledby={titleId}>
              <img className="diagram-image" src={picture} alt={alt} data-dim={dimmed ? "" : undefined} />
            </div>
          ) : null}
          {!picture && !failed ? <p className="diagram-drawing muted text-sm">{t("diagram.drawing")}</p> : null}
        </Card.Body>
      )}
      <div className="sr-only" role="status" aria-live="polite">{said}</div>
    </Card>
  );
}
