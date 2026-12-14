/* Meter (CL-674, design/README.md "Display element: meter"): the progress of N of M, a display element of the kit (a value with `role="progressbar"`; nothing in it is operated: not a sixth primitive).
   It writes no class of its own: the kit's `.progress-meter`, `.progress-bar`, `.progress-ring` and `.progress-text` draw it. `percent` is passed through untouched (no clamp, no NaN guard: what the
   four screens that drew it by hand did); `label` is the `aria-label`, `text` both the `aria-valuetext` and the visible number; `shape` is a bar (default), a ring or nothing (the text alone);
   `done` (or a `percent` of 100) takes the done fill; `showText={false}` leaves the visible number out. The rest (a `data-testid`) goes to the root span. Lives beside the other display elements
   (Icon, Avatar, ProjectMark); callers keep their own strings. */
import type { CSSProperties } from "react";

export interface MeterProps {
  percent: number;
  label: string;
  text: string;
  shape?: "bar" | "ring" | "none";
  done?: boolean;
  showText?: boolean;
  "data-testid"?: string;
}

export function Meter({ percent, label, text, shape = "bar", done = false, showText = true, ...rest }: MeterProps) {
  const full = done || percent === 100;
  return (
    <span className="progress-meter" role="progressbar" aria-label={label} aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100} aria-valuetext={text} style={{ "--progress": percent } as CSSProperties} {...rest}>
      {shape === "bar" ? <span className={full ? "progress-bar progress-bar-done" : "progress-bar"} aria-hidden="true" /> : null}
      {shape === "ring" ? (
        <svg className={full ? "progress-ring progress-ring-done" : "progress-ring"} viewBox="0 0 16 16" aria-hidden="true">
          <circle className="ring-track" cx="8" cy="8" r="6" pathLength="100" />
          <circle className="ring-fill" cx="8" cy="8" r="6" pathLength="100" />
        </svg>
      ) : null}
      {showText ? <span className="progress-text">{text}</span> : null}
    </span>
  );
}
