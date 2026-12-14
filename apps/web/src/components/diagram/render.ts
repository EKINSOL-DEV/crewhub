/* The mermaid half of a diagram (CL-122 M1). Only this file imports the library, and it is only reached through `loadRenderer()`, so mermaid
   (about 1 MB) is a separate chunk that a page without a diagram never fetches.

   Safety, in layers: the source is drawn with `securityLevel: "strict"` (mermaid sanitises labels and refuses click handlers and HTML);
   labels are plain SVG text (`htmlLabels: false`, so no foreignObject); the SVG that comes back is checked and refused when it holds a
   script, a foreignObject, an event handler or a script URL; and the caller shows it as an <img> with a data: URL, where an SVG can run
   no script and load no resource, whatever it contains. */
import mermaid from "mermaid";
import { DiagramError, DRAW_TIMEOUT_MS, withTimeout } from "./errors";
import { hasSettings, refuse, withoutDirectives } from "./limits";
import type { DiagramTheme } from "./theme";

let queue: Promise<unknown> = Promise.resolve();
let seq = 0;

/* Mermaid keeps one global configuration and one working area: draw one diagram at a time. The cap (./errors.ts) counts from the start of the job and a
   given-up job frees the queue here, but mermaid has an internal queue of its own: a call that is still stuck inside it can delay the jobs after it
   (they are then given up on in turn, with the same error) until it ends. */
export function serial<T>(job: () => Promise<T>, ms = DRAW_TIMEOUT_MS): Promise<T> {
  const timed = () => withTimeout(job, ms);
  const run = queue.then(timed, timed);
  queue = run.catch(() => undefined);
  return run;
}

const UNSAFE = /<\s*script|<\s*foreignObject|<\s*iframe|<\s*object|<\s*embed|\son[a-z]+\s*=|javascript\s*:|data\s*:\s*text\/html/i;

/** The SVG as an image needs a size of its own: mermaid says `width="100%"` and leaves the size to CSS. */
function sized(svg: string): string {
  const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
  const root = doc.documentElement;
  if (root.localName !== "svg" || doc.querySelector("parsererror")) throw new DiagramError("notSvg", "The diagram came back as something other than SVG.");
  const box = (root.getAttribute("viewBox") ?? "").trim().split(/[\s,]+/).map(Number);
  if (box.length !== 4 || box.some((n) => !Number.isFinite(n)) || box[2] <= 0 || box[3] <= 0) throw new DiagramError("noSize", "The diagram has no size.");
  root.setAttribute("width", String(Math.ceil(box[2])));
  root.setAttribute("height", String(Math.ceil(box[3])));
  root.removeAttribute("style");
  root.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  return new XMLSerializer().serializeToString(root);
}

export interface Drawn {
  /** An SVG document, sized, with literal colours. */
  svg: string;
}

/** Draws `source` or throws an Error whose message says what is wrong in the diagram text. */
export function drawDiagram(source: string, theme: DiagramTheme, signal?: AbortSignal): Promise<Drawn> {
  /* Bounded before anything else: mermaid's own preprocessing is quadratic on some texts (see ./limits.ts). The caller checks too; this is the door. */
  if (refuse(source)) return Promise.reject(new DiagramError("tooLarge", "The diagram is too large."));
  const text = withoutDirectives(source);
  if (hasSettings(text)) return Promise.reject(new DiagramError("settings", "The diagram holds settings that cannot be removed."));
  return serial(async () => {
    /* A caller that has gone (the text changed, the panel closed) is not drawn for: a job that waited in the queue is skipped, so heavy diagrams do not pile up. */
    if (signal?.aborted) throw new DiagramError("cancelled", "The drawing was cancelled.");
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      suppressErrorRendering: true,
      maxTextSize: 20_000,
      maxEdges: 200,
      /* What the text may not set for itself (a directive or front matter): these keys are fixed here. */
      secure: ["secure", "securityLevel", "startOnLoad", "maxTextSize", "maxEdges", "suppressErrorRendering", "htmlLabels", "flowchart", "theme", "themeVariables", "themeCSS", "fontFamily", "altFontFamily", "dompurifyConfig", "deterministicIds", "logLevel"],
      htmlLabels: false,
      flowchart: { htmlLabels: false },
      theme: "base",
      themeVariables: { ...theme, fontFamily: "system-ui, sans-serif", fontSize: "14px" },
      fontFamily: "system-ui, sans-serif",
    });
    const id = `crewhub-diagram-${++seq}`;
    /* Mermaid measures text, so it needs a place in the document; that place is off screen, empty, and removed afterwards. */
    const stage = document.createElement("div");
    stage.setAttribute("aria-hidden", "true");
    stage.style.cssText = "position:fixed;left:-10000px;top:0;width:1000px;height:1000px;overflow:hidden;pointer-events:none";
    document.body.appendChild(stage);
    try {
      await mermaid.parse(text);
      if (signal?.aborted) throw new DiagramError("cancelled", "The drawing was cancelled.");
      const { svg } = await mermaid.render(id, text, stage);
      if (UNSAFE.test(svg)) throw new DiagramError("unsafe", "The diagram holds markup that is not allowed.");
      return { svg: sized(svg) };
    } finally {
      stage.remove();
      document.getElementById(id)?.remove();
      document.getElementById(`d${id}`)?.remove();
    }
  });
}
