/* The modal behaviour of the Card's dialog form (CL-610): the props to spread on a native `<dialog className="card-dialog ...">` around a Card. Not a component and no new look:
   the markup, the Card and kit.css stay in each dialog. One rule for the desktop dialogs, as the phone's CardSheet has one:
   - it opens as a modal when it is mounted (or when `open` turns true, for a dialog that stays mounted while closed) and closes when it goes away;
   - Escape calls `onClose` (the browser's own close is prevented), unless `dismiss` is false (a dialog that must be answered);
   - the opener is remembered when the dialog opens and gets the focus back when it closes: removing an open <dialog> from the DOM does not give it back by itself;
   - the first focus is the browser's choice (the first control), or `initialFocus`: a ref (the close Button) or "dialog" (the dialog itself; give it tabIndex={-1});
   - a click outside calls `onClose` only when `backdrop` is set, and only when the press AND the release were both on the backdrop (selecting text and letting go
     outside must not close it);
   - Tab and Shift+Tab wrap inside: a modal <dialog> keeps the page behind inert, but the browser would hand the focus to its own chrome after the last control;
   - where `showModal` does not exist (jsdom) the `open` attribute is set instead. */
import { useEffect, useRef, type KeyboardEvent, type MouseEvent, type RefObject, type SyntheticEvent } from "react";

export interface CardDialogOptions {
  /** Default true: the dialog is open for as long as it is mounted. A dialog that stays mounted while closed passes its flag. */
  open?: boolean;
  onClose: () => void;
  /** Default true. False: Escape does nothing (the dialog leaves only by its own buttons). */
  dismiss?: boolean;
  /** Default false: a click outside the dialog does nothing. */
  backdrop?: boolean;
  /** Default: the browser's choice (the first control). */
  initialFocus?: RefObject<HTMLElement | null> | "dialog";
}

export interface CardDialogProps {
  ref: RefObject<HTMLDialogElement | null>;
  onCancel: (e: SyntheticEvent<HTMLDialogElement>) => void;
  onKeyDown: (e: KeyboardEvent<HTMLDialogElement>) => void;
  onMouseDown: (e: MouseEvent<HTMLDialogElement>) => void;
  onClick: (e: MouseEvent<HTMLDialogElement>) => void;
}

const isShown = (el: HTMLElement) => typeof el.checkVisibility !== "function" || el.checkVisibility(); // jsdom has no checkVisibility
const TABBABLE = 'button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex="0"]';

/** The Tab rule of a modal dialog, for a dialog that wires the rest itself (the phone-width chat): Tab on the last control goes to the first, Shift+Tab on the first to the last; a hidden control is no end of the loop. */
export function wrapTabInDialog(e: { key: string; shiftKey: boolean; currentTarget: EventTarget | null; preventDefault: () => void }): void {
  if (e.key !== "Tab") return;
  const items = [...(e.currentTarget as HTMLElement).querySelectorAll<HTMLElement>(TABBABLE)].filter(isShown);
  const first = items[0];
  const last = items[items.length - 1];
  if (!first || !last) return;
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}

/** The same Tab rule for a dialog that is not spread with `useCardDialog` (the phone-width chat opens and closes itself): listens on the dialog element for as long as it is mounted. */
export function useTabWrap(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const el = ref.current;
    el?.addEventListener("keydown", wrapTabInDialog);
    return () => el?.removeEventListener("keydown", wrapTabInDialog);
  }, [ref]);
}

export function useCardDialog({ open = true, onClose, dismiss = true, backdrop = false, initialFocus }: CardDialogOptions): CardDialogProps {
  const ref = useRef<HTMLDialogElement>(null);
  const latest = useRef({ onClose, dismiss, backdrop, initialFocus });
  useEffect(() => {
    latest.current = { onClose, dismiss, backdrop, initialFocus };
  });
  const pressedOutside = useRef(false);
  useEffect(() => {
    const d = ref.current;
    if (!d || !open) return;
    const active = document.activeElement;
    const opener = active instanceof HTMLElement && active !== document.body ? active : null;
    if (!d.open) {
      if (typeof d.showModal === "function") d.showModal();
      else d.setAttribute("open", ""); // jsdom
    }
    const first = latest.current.initialFocus;
    if (first === "dialog") d.focus();
    else if (first) first.current?.focus(); // explicitly: what showModal() focuses first is the browser's choice
    return () => {
      if (typeof d.close === "function") d.close();
      else d.removeAttribute("open");
      if (opener?.isConnected) opener.focus();
    };
  }, [open]);
  return {
    ref,
    onCancel: (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (latest.current.dismiss) latest.current.onClose();
    },
    onKeyDown: wrapTabInDialog,
    onMouseDown: (e) => {
      pressedOutside.current = e.target === e.currentTarget;
    },
    onClick: (e) => {
      if (latest.current.backdrop && e.target === e.currentTarget && pressedOutside.current) latest.current.onClose();
      pressedOutside.current = false;
    },
  };
}
