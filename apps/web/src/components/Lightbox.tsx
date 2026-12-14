/* The picture at the size of the window (CL-180): a native <dialog> of the card-dialog variant with the modifier card-lightbox (the browser traps the
   focus, makes the page behind inert and closes on Escape), its header holding the title and the Download and Close Buttons, the picture at fit size on
   the sunken body. Shared by a diagram and a chat image. Escape and the close Button end it; the opener gets the focus back through `useReturnFocus`. */
import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { Icon } from "./Icon";
import { Button, Card, useCardDialog } from "./primitives";

/** Saves the file at `url` under `name` (a same-origin attachment or a data: URL). */
export function saveFile(url: string | undefined, name: string) {
  if (!url) return;
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
}

/** The focus goes back to the opener's Button once the dialog is gone (while it is open the page behind is inert). */
export function useReturnFocus(open: boolean) {
  const opener = useRef<HTMLButtonElement>(null);
  const was = useRef(false);
  useEffect(() => {
    if (was.current && !open) opener.current?.focus();
    was.current = open;
  }, [open]);
  return opener;
}

/** The words of the zoom controls (CL-252): a diagram is opened with them, a chat picture without. */
export interface ZoomLabels { in: string; out: string; fit: string; hint: string; level: (percent: number) => string }
const MIN_ZOOM = 0.5;
const MAX_ZOOM = 8;
const STEP = 1.25;
const PAN_KEY = 48;

/* Zoom and pan of the picture in the lightbox (CL-252). The view is `scale(s)` after `translate(x, y)` around the centre of the body, where the picture sits at its
   FIT size (s = 1 is "fit to the window", the default). Zoom keeps the point under the pointer still. Ctrl or Cmd + wheel (a trackpad pinch arrives as the same wheel
   with ctrlKey) zooms, a plain wheel moves, a drag moves, two fingers pinch, `+` `-` `0` and the arrow keys do the same from the keyboard. */
function useZoomPan() {
  const body = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ s: 1, x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const pointers = useRef(new Map<number, { x: number; y: number }>());
  const zoomAt = useCallback((factor: number, at?: { x: number; y: number }) => {
    setView((v) => {
      const s = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, v.s * factor));
      const k = s / v.s;
      const r = body.current?.getBoundingClientRect();
      const px = at && r ? at.x - (r.left + r.width / 2) : 0;
      const py = at && r ? at.y - (r.top + r.height / 2) : 0;
      return { s, x: px - (px - v.x) * k, y: py - (py - v.y) * k };
    });
  }, []);
  const move = useCallback((dx: number, dy: number) => setView((v) => ({ ...v, x: v.x + dx, y: v.y + dy })), []);
  const fit = useCallback(() => setView({ s: 1, x: 0, y: 0 }), []);
  useEffect(() => {
    const el = body.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      if (e.ctrlKey || e.metaKey) zoomAt(Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.005)), { x: e.clientX, y: e.clientY });
      else move(-e.deltaX, -e.deltaY);
    };
    el.addEventListener("wheel", wheel, { passive: false });  // a passive listener cannot stop the browser's own page zoom
    return () => el.removeEventListener("wheel", wheel);
  }, [zoomAt, move]);
  const spread = () => { const [a, b] = [...pointers.current.values()]; return a && b ? { d: Math.hypot(a.x - b.x, a.y - b.y), at: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } } : null; };
  const handlers = {
    onPointerDown: (e: PointerEvent<HTMLDivElement>) => { e.currentTarget.setPointerCapture(e.pointerId); pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY }); setDragging(true); },
    onPointerMove: (e: PointerEvent<HTMLDivElement>) => {
      const last = pointers.current.get(e.pointerId);
      if (!last) return;
      const before = spread();
      pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
      const now = spread();
      if (before && now) { if (before.d > 0) zoomAt(now.d / before.d, now.at); move(now.at.x - before.at.x, now.at.y - before.at.y); }
      else move(e.clientX - last.x, e.clientY - last.y);
    },
    onPointerUp: (e: PointerEvent<HTMLDivElement>) => { pointers.current.delete(e.pointerId); if (!pointers.current.size) setDragging(false); },
    onPointerCancel: (e: PointerEvent<HTMLDivElement>) => { pointers.current.delete(e.pointerId); if (!pointers.current.size) setDragging(false); },
    onKeyDown: (e: KeyboardEvent<HTMLDivElement>) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const keys: Record<string, () => void> = {
        "+": () => zoomAt(STEP), "=": () => zoomAt(STEP), "-": () => zoomAt(1 / STEP), "0": fit,
        ArrowLeft: () => move(PAN_KEY, 0), ArrowRight: () => move(-PAN_KEY, 0), ArrowUp: () => move(0, PAN_KEY), ArrowDown: () => move(0, -PAN_KEY),
      };
      if (keys[e.key]) { e.preventDefault(); keys[e.key](); }
    },
  };
  return { body, view, dragging, zoomAt, fit, handlers };
}

export function Lightbox({ title, src, alt, imgClass, downloadLabel, downloadName, closeLabel, onClose, zoom }: {
  title: string; src: string; alt: string; imgClass?: string; downloadLabel: string; downloadName: string; closeLabel: string; onClose: () => void; zoom?: ZoomLabels;
}) {
  const z = useZoomPan();
  const percent = Math.round(z.view.s * 100);
  const id = useId();
  const { onKeyDown: wrapTab, ...dialog } = useCardDialog({ onClose, backdrop: true });
  return (
    <dialog {...dialog} className="card-dialog card-lightbox" aria-labelledby={id} onKeyDown={(e) => { if (e.key === "Escape") e.stopPropagation(); wrapTab(e); }}>
      <Card>
        <Card.Header title={title} titleId={id} action={
          <div className="lightbox-actions">
            {zoom ? <>
              <Button variant="ghost" size="sm" iconOnly icon={<Icon name="dash" />} aria-label={zoom.out} disabled={z.view.s <= MIN_ZOOM} onClick={() => z.zoomAt(1 / STEP)} />
              <span className="lightbox-level" aria-hidden="true">{percent}%</span>
              <Button variant="ghost" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={zoom.in} disabled={z.view.s >= MAX_ZOOM} onClick={() => z.zoomAt(STEP)} />
              <Button variant="ghost" size="sm" onClick={z.fit}>{zoom.fit}</Button>
            </> : null}
            <Button variant="ghost" size="sm" iconOnly icon={<Icon name="download" />} aria-label={downloadLabel} onClick={() => saveFile(src, downloadName)} />
            <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" />} aria-label={closeLabel} onClick={onClose} autoFocus />
          </div>
        } />
        {zoom ? (
          <div ref={z.body} className="lightbox-body lightbox-zoom" data-dragging={z.dragging ? "" : undefined} tabIndex={0} role="group" aria-label={zoom.hint} {...z.handlers}>
            <img className={imgClass} src={src} alt={alt} draggable={false} style={{ transform: `translate(${z.view.x}px, ${z.view.y}px) scale(${z.view.s})` }} />
            <span className="sr-only" role="status" aria-live="polite">{zoom.level(percent)}</span>
          </div>
        ) : (
          <div className="lightbox-body">
            <img className={imgClass} src={src} alt={alt} />
          </div>
        )}
      </Card>
    </dialog>
  );
}
