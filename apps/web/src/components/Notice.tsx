/* The one notice block of the app: what a page says when its thing is gone, off or failed to load. The kit's `.empty` alone (a title, one sentence, at most one Button), never together
   with a "Loading…" line or the empty rest of the page. `Unless` leaves a part of a page out while that block stands. Both are compositions of the kit, no new primitive.
   Used by the phone and the desktop pages, and by `FeatureOff` (board/FeatureOff.tsx). */
import type { ReactNode } from "react";
import { Button } from "./primitives";
import "./board/board.css";

export type NoticeWay = { label: string; to: string } | { label: string; onClick: () => void };

/** The props of the Button for a way: a link (`to`) or a click. The label is the Button's text, never an attribute. */
function wayProps(way: NoticeWay): { to: string } | { onClick: () => void } {
  return "to" in way ? { to: way.to } : { onClick: way.onClick };
}

/* `heading`: the notice IS the page (not found, could not load): its title is the page's level-1 heading for a screen reader, drawn at the same size as every other notice's title (an `h1`
   would be drawn at the page-title size). */
const HEADING = { role: "heading", "aria-level": 1 } as const;

export function Notice({ title, text, way, testId, alert = true, heading = false }: { title: string; text: string; way?: NoticeWay; testId?: string; alert?: boolean; heading?: boolean }) {
  return (
    <div className="empty board-state" role={alert ? "alert" : undefined} data-testid={testId}>
      <span className="empty-title" {...(heading ? HEADING : {})}>{title}</span>
      <span className="empty-text">{text}</span>
      {way ? <Button size="sm" {...wayProps(way)}>{way.label}</Button> : null}
    </div>
  );
}

export function Unless({ when, children }: { when: boolean; children: ReactNode }) {
  return when ? null : <>{children}</>;
}
