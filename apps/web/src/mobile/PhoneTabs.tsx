/* CL-474 slice 8c: a settings section's pages on a phone as one scrolling row of segmented buttons (the kit's segmented-scroll), instead of the side menu. The current page is
   the one whose path matches. Used by the project's pages and by the Projects section (projects, types, templates).
   CL-610.10: the row scrolls sideways by itself to the pressed button when the page changes, so the tab a person is on is on the screen (eight tabs do not fit in 390 px). Only the
   row's own scroll position is set: the page is never scrolled. */
import { useEffect, useRef } from "react";
import { matchPath, parsePath, useLocation, useNavigate } from "react-router-dom";
import { Button } from "../components/primitives";
import "./pages/settings-phone.css";

/** Puts the pressed button of the row in its middle (as far as the row can scroll). */
function showPressed(row: HTMLElement | null) {
  const pressed = row?.querySelector<HTMLElement>('[aria-pressed="true"]');
  if (!row || !pressed) return;
  const box = row.getBoundingClientRect();
  const at = pressed.getBoundingClientRect();
  row.scrollLeft += at.left - box.left - (box.width - at.width) / 2;
}

export function PhoneTabs({ label, items, testId }: { label: string; items: readonly { key: string; label: string; to: string; end?: boolean }[]; testId?: string }) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => showPressed(row.current), [pathname]);
  return (
    <div ref={row} className="segmented-scroll settings-pages" role="group" aria-label={label} data-testid={testId}>
      {items.map((i) => (
        <Button key={i.key} variant="segmented" pressed={matchPath({ path: parsePath(i.to).pathname ?? "", end: i.end ?? false }, pathname) !== null} onClick={() => navigate(i.to)}>{i.label}</Button>
      ))}
    </div>
  );
}
