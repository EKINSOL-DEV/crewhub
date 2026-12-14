/* Diagram colours from the design tokens (CL-122 M1). The tokens are `color-mix(in oklab, ...)` values, which mermaid's colour parser
   cannot read, so each token is resolved the way the browser paints it (a probe element's computed colour, drawn on a canvas pixel) into a
   plain `rgb(r, g, b)`. The diagram is baked into an image, so it cannot see the page's CSS: it gets literal colours, and is drawn again
   when the theme changes. Where a colour cannot be resolved (no canvas), the key is left out and mermaid keeps its own default. */
import { useEffect, useState } from "react";

export type DiagramTheme = Record<string, string>;

/** Token name -> mermaid `base` theme variable. */
const MAP: Record<string, string> = {
  background: "--surface",
  primaryColor: "--surface-sunken",
  primaryTextColor: "--text",
  primaryBorderColor: "--border-input",
  secondaryColor: "--accent-soft",
  secondaryTextColor: "--text",
  secondaryBorderColor: "--accent-strong",
  tertiaryColor: "--surface",
  tertiaryTextColor: "--text",
  tertiaryBorderColor: "--border-strong",
  lineColor: "--text-muted",
  textColor: "--text",
  mainBkg: "--surface-sunken",
  nodeBorder: "--border-input",
  clusterBkg: "--surface",
  clusterBorder: "--border-strong",
  titleColor: "--text",
  edgeLabelBackground: "--surface",
  noteBkgColor: "--accent-soft",
  noteTextColor: "--text",
  noteBorderColor: "--accent-strong",
  actorBkg: "--surface-sunken",
  actorBorder: "--border-input",
  actorTextColor: "--text",
  actorLineColor: "--text-muted",
  signalColor: "--text-muted",
  signalTextColor: "--text",
  labelBoxBkgColor: "--surface-sunken",
  labelBoxBorderColor: "--border-input",
  labelTextColor: "--text",
  loopTextColor: "--text",
  activationBkgColor: "--accent-soft",
  activationBorderColor: "--accent-strong",
};

let probe: HTMLElement | null = null;
let ctx: CanvasRenderingContext2D | null | undefined;

/** One token as `rgb(r, g, b)`, or null when this environment cannot say (jsdom, no canvas). */
export function tokenRgb(token: string): string | null {
  if (typeof document === "undefined") return null;
  if (ctx === undefined) {
    try {
      ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    } catch {
      ctx = null;
    }
  }
  if (!ctx) return null;
  probe ??= Object.assign(document.createElement("span"), { hidden: true });
  document.body.appendChild(probe);
  probe.style.color = `var(${token})`;
  const painted = getComputedStyle(probe).color;
  probe.remove();
  if (!painted) return null;
  try {
    ctx.clearRect(0, 0, 1, 1);
    ctx.fillStyle = "rgb(0 0 0)";
    ctx.fillStyle = painted;
    ctx.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data;
    return a === 0 ? null : `rgb(${r}, ${g}, ${b})`;
  } catch {
    return null;
  }
}

export function diagramTheme(): DiagramTheme {
  const out: DiagramTheme = {};
  for (const [name, token] of Object.entries(MAP)) {
    const c = tokenRgb(token);
    if (c) out[name] = c;
  }
  return out;
}

/** Whether the page is in its dark theme now: the `data-theme` choice, or the system scheme while there is none. */
export function isDarkTheme(): boolean {
  const chosen = typeof document === "undefined" ? null : document.documentElement.getAttribute("data-theme");
  if (chosen === "dark" || chosen === "light") return chosen === "dark";
  return typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches;
}

/** Changes whenever the theme does (the `data-theme` attribute, or the system scheme while it is on "system"). */
export function useThemeTick(): number {
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const bump = () => setTick((n) => n + 1);
    const obs = new MutationObserver(bump);
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const mq = typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: dark)") : null;
    mq?.addEventListener("change", bump);
    return () => {
      obs.disconnect();
      mq?.removeEventListener("change", bump);
    };
  }, []);
  return tick;
}
