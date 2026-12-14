/* CL-474: the phone's card-sheet, shared by every phone page. A native modal <dialog> (the browser traps the focus, makes the page behind inert, closes on
   Escape and returns the focus) anchored to the bottom edge, around the kit's `.card.card-sheet`: grip, title, the body, then a footer. The footer is a
   Close button unless `footer` is given (`null` = none). Placement is `.sheet-dialog` in mobile.css. */
import { useEffect, useRef, type ReactNode } from "react";
import { Icon, type IconName } from "../components/Icon";
import { Button, Card, Menu } from "../components/primitives";
import { useT } from "../i18n";

/* `opener` is the element that opened the sheet (a handler passes event.currentTarget): a tap does not focus a button in Safari, so document.activeElement can be
   some other element then; it stays only the fallback when no opener is given. */
export function CardSheet({ title, onClose, children, footer, opener }: { title: string; onClose: () => void; children: ReactNode; footer?: ReactNode; opener?: HTMLElement | null }) {
  const { t } = useT();
  const ref = useRef<HTMLDialogElement>(null);
  /* Opens modal on mount. The opener (else the element that had the focus) gets the focus back when the sheet goes away (removing an open <dialog> from the DOM does not return it),
     and the chosen row (or the first) takes the focus inside. */
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    const back = opener ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    if (!d.open) d.showModal();
    (d.querySelector<HTMLElement>('[aria-checked="true"]') ?? d.querySelector<HTMLElement>(".menu-item"))?.focus();
    return () => {
      if (d.open) d.close();
      if (back?.isConnected) back.focus();
    };
  }, [opener]);
  return (
    <dialog ref={ref} className="sheet-dialog" aria-label={title} onCancel={(e) => { e.preventDefault(); onClose(); }} onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <Card variant="sheet">
        <div className="card-sheet-grip" aria-hidden="true" />
        <Card.Header title={title} />
        {children}
        {footer === null ? null : <div className="card-sheet-footer">{footer ?? <Button onClick={onClose}>{t("common.close")}</Button>}</div>}
      </Card>
    </dialog>
  );
}

export interface Choice {
  value: string;
  label: string;
  icon?: IconName;
  /** The destructive choice: the Menu primitive's danger look (`is-danger`). */
  danger?: boolean;
}

/* One choice out of a few: the kit's radio menu rows (`.menu-item`, a check on the chosen one). Picking calls `onPick`; the caller closes the sheet.
   `value` as an ARRAY makes it a set of checkboxes instead (a filter): each pick toggles its row in the caller's array and the sheet stays open.
   It keeps the keys its roles promise: ArrowUp/ArrowDown move the focus (Home/End to the ends), one Tab stop that follows the focus (the chosen row, else the first, until a row is focused), so Tab leaves the list from any row. */
interface ChoiceListProps {
  title: string;
  choices: readonly Choice[];
  value: string | readonly string[];
  onPick: (v: string) => void;
  /** A visible group label above the rows (the kit's `.menu-label`, as the Menu primitive draws a `{ group }` item). */
  heading?: string;
}

export function ChoiceList({ title, choices, value, onPick, heading }: Readonly<ChoiceListProps>) {
  const many = typeof value !== "string";
  const on = (v: string) => (typeof value === "string" ? v === value : value.includes(v));
  return (
    <Menu
      trigger="list"
      name={title}
      heading={heading}
      mode={many ? "checkbox" : "radio"}
      items={choices.map((c) => ({ label: c.label, value: c.value, icon: c.icon ? <Icon name={c.icon} /> : undefined, danger: c.danger, checked: on(c.value), onSelect: () => onPick(c.value) }))}
    />
  );
}
