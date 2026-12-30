/* Menu primitive (design system: Menu): a dropdown of a short list of actions or choices, opened from a Button.
   Escape closes it and returns focus to the trigger, an outside press or Tab closes it, arrows/Home/End move focus.
   `multiple` makes the rows checkboxes that keep the menu open (filters); otherwise a row is an action that closes it.
   Variant `trigger: "context"` has no trigger button: it opens at a point (the pointer, or a focused element via the ContextMenu
   key / Shift+F10, see `useContextMenu`), supports `submenu` rows (→ opens, ← closes) and one inline `form` after the list.
   Variant `trigger: "combobox"` opens from a Field instead of a Button: typing in the field fills the list (ARIA combobox +
   listbox). The focus stays in the field; arrows move the active row, Enter or a click chooses it, Escape closes the list.
   Variant `trigger: "more"` is a row's "more" menu (CL-664): the same dropdown behind an icon-only ghost button with the "more" glyph; `name` is both the button's accessible name and the list's.
   Variant `trigger: "list"` is the list with no trigger, always shown: the content of a phone sheet (CL-664; the kit styles it as `.card-sheet .menu`). `mode` `radio` or `checkbox` makes the rows `menuitemradio` / `menuitemcheckbox`
   with ONE tab stop that follows the focus (the chosen row, else the first, until a row is focused) and the keys those roles promise: ArrowUp/ArrowDown move the focus (Home/End to the ends); `action` rows are plain `menuitem` buttons
   (each its own tab stop, no keys of their own), and a `disabled` one is `aria-disabled` and does nothing. A row is `{ label, value?, icon?, danger?, checked?, disabled?, onSelect? }`; `heading` is a visible group label above the rows.
   Variant `trigger: "filter"` is a filter menu (CL-664): the same dropdown, its button says the filter's name, or "<name>: n selected" while `count` choices are on, and is `active` then. */
import {
  useCallback, useEffect, useId, useLayoutEffect, useRef, useState,
  type FormEvent, type KeyboardEvent, type MouseEvent as ReactMouseEvent, type PointerEvent as ReactPointerEvent, type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button, type ButtonVariant } from "./Button";
import { cx } from "./cx";
import { Field } from "./Field";

export type MenuItem =
  | {
      label: string; value?: string; hint?: string; icon?: ReactNode; danger?: boolean; checked?: boolean; onSelect?: () => void;
      /** The default and the context variant: the row shows (with its `hint`, the reason) but cannot be chosen: `aria-disabled`, it stays focusable and the menu stays open. */
      disabled?: boolean;
      /** Context variant only: choosing the row does not close the menu (with `checked`, a checkbox row: several toggles in a row). */
      keepOpen?: boolean;
      /** Context variant only: the row unfolds these items under itself instead of acting. */
      submenu?: MenuItem[];
      /** Combobox variant only: a chip at the end of the row (a ticket's status). */
      trail?: ReactNode;
      /** Search variant only: the row is the exact key typed (a coral edge). */
      exact?: boolean;
    }
  | { separator: true }
  | { group: string };

/** Context variant only: a one-line input with a submit button under the list. `onSubmit` returns whether it worked; only then the menu closes. */
export interface MenuForm {
  label: string;
  placeholder?: string;
  submitLabel: string;
  onSubmit: (text: string) => boolean | Promise<boolean>;
}

export interface ContextMenuProps {
  trigger: "context";
  /** Viewport point the menu opens at; null = closed. */
  at: { x: number; y: number } | null;
  /** `refocus`: give the focus back to the element the menu was opened from. */
  onClose: (refocus: boolean) => void;
  items: MenuItem[];
  /** An inline form after the list (a quick comment). It is a `role="group"`, not a menu row: arrows still reach its input and button. */
  form?: MenuForm;
  /** Accessible name of the list. */
  name: string;
}

export type MenuChipTone = "status" | "status-rejected" | "priority" | "milestone";
const CHIP_TONE: Record<MenuChipTone, string> = { status: "chip-status", "status-rejected": "chip-status chip-rejected", priority: "chip-priority", milestone: "chip-milestone" };

export interface DropdownMenuProps {
  /** `variant: "chip"` makes the trigger a `button.chip.chip-menu` (a value that opens its choices, e.g. a ticket's status) with the
      `.menu-caret` chevron, at the control height;
      `className` and `data` (rendered as `data-*`) also reach a Button trigger (the graph toolbar's `toolbar-btn-menu` and its `data-tip`); `disabled` (aria-disabled, does not open) is for the chip variant; `ariaLabel`
      names either kind, for a trigger whose label is only an icon. */
  trigger: {
    label: ReactNode;
    icon?: ReactNode;
    variant?: ButtonVariant | "chip";
    /** The chip variant's look (CL-664): the class the kit gives a ticket property's trigger after `chip chip-menu` (`status` = `chip-status`, `status-rejected` = `chip-status chip-rejected`, `priority`, `milestone`). */
    tone?: MenuChipTone;
    /** A chevron after the label (after the icon of an icon-only trigger): the `.menu-caret` the `chip` variant always draws, for a Button trigger that opens a list (CL-664). */
    caret?: boolean;
    size?: "md" | "sm";
    active?: boolean;
    className?: string;
    data?: Record<string, string>;
    ariaLabel?: string;
    disabled?: boolean;
  } & (
    | { iconOnly?: false }
    /** Icon-only button trigger: the label is not drawn, so the accessible name is required. */
    | { iconOnly: true; ariaLabel: string }
  );
  items: MenuItem[];
  /** Accessible name of the list. */
  name?: string;
  align?: "start" | "end";
  multiple?: boolean;
  onSelect?: (item: MenuItem) => void;
  className?: string;
  /** Which row takes focus when the menu opens: the first (default) or the checked one, else the first. */
  initialFocus?: "first" | "checked";
}

export interface ComboboxMenuProps {
  trigger: "combobox";
  /** The Field that is the combobox. Its label is always there; `hideLabel` keeps it for assistive tech only. */
  field: { label: string; hideLabel?: boolean; placeholder?: string; size?: "md" | "sm"; id?: string; maxLength?: number };
  text: string;
  onText: (text: string) => void;
  /** The rows that match the text (`label`, `hint`, `trail`, `checked`, `onSelect`); separators and group labels are not drawn. */
  items: MenuItem[];
  /** One line about the list ("3 tickets match", "No ticket matches"): always announced, and shown in place of an empty list. */
  status?: string;
  /** The rows are not the answer to the text yet: they show but cannot be chosen (`aria-disabled`, no active row); Enter
      waits for the answer and then chooses its first row. */
  busy?: boolean;
  /** Accessible name of the list. */
  name: string;
  /** Rows are checked one by one (`checked`) and the list stays open; otherwise choosing a row closes it. */
  multiple?: boolean;
  className?: string;
  /** The search variant (CL-112, `menu-search`): the top bar's search box. Group labels of `items` ({ group }) are drawn, `foot` ends
      the list (how many are shown, which keys work), `note` is drawn in place of an empty list (idle, no hits, an error with a
      button: `error` makes it an alert), `busyLabel` names the spinner shown in the field while the rows are not the answer yet,
      `clearOnEscape` makes a second Escape (the list is closed already) clear the text, `onEscape` is called by an Escape that has nothing left to close or clear (a phone's overlay closes), `wide` lays the list over the full width
      under the top bar (a phone). */
  search?: { foot?: ReactNode; note?: ReactNode; error?: boolean; busyLabel?: string; clearOnEscape?: boolean; wide?: boolean; onEscape?: () => void };
}

/** The strips variant (CL-117, `menu-strips`): a small count button (a status dot and its number) that opens the same result strips as the
    search (key, title, status chip) in a floating list, on pointer hover, on keyboard focus, or on a click/tap. The list is drawn in
    a portal at the button, so a scrolling sidebar cannot clip it. Enter, click or ArrowDown on the button moves the focus into the list. */
export interface StripsMenuProps {
  trigger: "strips";
  /** The count button: `icon` (the status icon), `label` (the number), `ariaLabel` (names both). `disabled` (an empty count) does not open. */
  button: { icon: ReactNode; label: ReactNode; ariaLabel: string; className?: string; disabled?: boolean };
  /** Rows of the strips (`label` = key, `hint` = title, `trail` = status chip, `onSelect`). */
  items: MenuItem[];
  /** Accessible name of the list. */
  name: string;
  /** Drawn in place of the rows while there are none (loading, an error). */
  note?: ReactNode;
  /** Ends the list (how many are shown). */
  foot?: ReactNode;
  /** Called when the list opens or closes, so the caller fetches the rows only while it is open. */
  onOpenChange?: (open: boolean) => void;
}

/** CL-664: a filter menu, the one spelling the filter bars used to write by hand. The trigger is the Button of the plain dropdown (`active` while `count` > 0) with the filter's
    icon; its label is the name, or "<name>: n selected" (`filter.selected`) while `count` choices are on, or `shown` when the screen has its own words for the chosen state. */
export interface FilterMenuProps {
  trigger: "filter";
  /** The filter's name: the button's text and the list's accessible name. */
  name: string;
  icon: ReactNode;
  /** How many choices are on (0: none; the button is active when it is more than 0). */
  count: number;
  /** What the button says instead of the name / the count line. */
  shown?: ReactNode;
  items: MenuItem[];
  multiple?: boolean;
  size?: "md" | "sm";
  initialFocus?: "first" | "checked";
}

/** CL-664: a row's "more" menu, the one spelling the lists wrote by hand: an icon-only ghost button with the `more` glyph, small, its list opening at the end. */
export interface MoreMenuProps {
  trigger: "more";
  /** The button's accessible name (its only text) and the list's. */
  name: string;
  items: MenuItem[];
  align?: "start" | "end";
  /** The glyph's size: `sm` (the default) or the icon's plain size. */
  iconSize?: "sm" | "md";
  className?: string;
  /** Like the dropdown's: does not open. */
  disabled?: boolean;
}

/** CL-664: a list with no trigger, always shown (the content of a phone sheet); see the header comment. */
export interface ListMenuProps {
  trigger: "list";
  /** The list's accessible name. */
  name: string;
  /** A visible group label above the rows (`.menu-label`, as a `{ group }` item is drawn). */
  heading?: string;
  /** `radio` (one chosen) or `checkbox` (a set): one tab stop and the arrow keys; `action`: plain rows. */
  mode: "radio" | "checkbox" | "action";
  items: MenuItem[];
}

export type MenuProps = DropdownMenuProps | ContextMenuProps | ComboboxMenuProps | StripsMenuProps | FilterMenuProps | MoreMenuProps | ListMenuProps;

/* A menu whose trigger sits inside a container that clips (an overflow that scrolls or hides: a board's scroll area, a card) would be cut off by it, or
   hidden under its neighbours: such a menu is drawn in a portal on the body, fixed at its trigger (in the modal <dialog> it sits in, if any: the top layer paints over, and makes inert, everything outside it). Anywhere else it stays inside its wrapper. */
function insideClip(el: HTMLElement | null): boolean {
  for (let p = el?.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
    const s = getComputedStyle(p);
    if (/auto|scroll|hidden|clip/.test(`${s.overflowX} ${s.overflowY}`)) return true;
  }
  return false;
}

/* Opened in its place, would the list run off the window or lie behind something (a bar or a field that stays in view)? Then it floats too: the row that takes the focus would move the page to come in sight. */
function outOfSight(el: HTMLElement | null): boolean {
  if (!el || typeof document.elementFromPoint !== "function") return false;
  el.hidden = false;
  const { left, right, top, bottom } = el.getBoundingClientRect();
  const seen = [left + 4, right - 4].every((x) => [top + 4, bottom - 4].every((y) => el.contains(document.elementFromPoint(x, y))));
  el.hidden = true;
  return !seen;
}

/* One floating list at a time, dropdown or strips: the one that was open shuts at once when another opens (a row's ⋯ menu and a
   status dot's strips lie over the same rows). */
let openMenu: (() => void) | null = null;
function claimOpen(close: () => void) {
  if (openMenu && openMenu !== close) openMenu();
  openMenu = close;
}
function releaseOpen(close: () => void) {
  if (openMenu === close) openMenu = null;
}

export function Menu(props: MenuProps) {
  if (props.trigger === "context") return <ContextMenu {...props} />;
  if (props.trigger === "combobox") return <ComboboxMenu {...props} />;
  if (props.trigger === "strips") return <StripsMenu {...props} />;
  if (props.trigger === "filter") return <FilterMenu {...props} />;
  if (props.trigger === "more") return <MoreMenu {...props} />;
  if (props.trigger === "list") return <ListMenu {...props} />;
  return <DropdownMenu {...props} />;
}

function ListMenu({ name, heading, mode, items }: ListMenuProps) {
  const [focused, setFocused] = useState<string | null>(null);
  const rows = items.filter((i): i is Extract<MenuItem, { label: string }> => "label" in i);
  const keyOf = (r: { value?: string; label: string }) => r.value ?? r.label;
  const choice = mode !== "action";
  const first = rows.find((r) => r.checked) ?? rows[0];
  const stop = focused !== null && rows.some((r) => keyOf(r) === focused) ? focused : first ? keyOf(first) : undefined;
  const move = (e: KeyboardEvent<HTMLUListElement>) => {
    const els = [...e.currentTarget.querySelectorAll<HTMLElement>(".menu-item")];
    const at = els.indexOf(document.activeElement as HTMLElement);
    const next = e.key === "ArrowDown" ? (at + 1) % els.length : e.key === "ArrowUp" ? (at - 1 + els.length) % els.length : e.key === "Home" ? 0 : e.key === "End" ? els.length - 1 : -1;
    if (next < 0 || els.length === 0) return;
    e.preventDefault();
    els[next].focus();
  };
  return (
    <ul className="menu" role="menu" aria-label={name} onKeyDown={choice ? move : undefined}>
      {heading ? <li className="menu-label" role="presentation">{heading}</li> : null}
      {rows.map((r) => (
        <li key={keyOf(r)} role="none">
          <button
            type="button"
            className={r.danger ? "menu-item is-danger" : "menu-item"}
            role={mode === "radio" ? "menuitemradio" : mode === "checkbox" ? "menuitemcheckbox" : "menuitem"}
            {...(choice ? { "aria-checked": !!r.checked, tabIndex: keyOf(r) === stop ? 0 : -1, onFocus: () => setFocused(keyOf(r)) } : { "aria-disabled": r.disabled || undefined })}
            onClick={() => { if (r.disabled) return; r.onSelect?.(); }}
          >
            {r.icon}
            {r.label}
          </button>
        </li>
      ))}
    </ul>
  );
}

function MoreMenu({ name, items, align = "end", iconSize = "sm", className, disabled }: MoreMenuProps) {
  return (
    <DropdownMenu
      name={name}
      align={align}
      className={className}
      trigger={{ label: name, iconOnly: true, ariaLabel: name, variant: "ghost", size: "sm", icon: iconSize === "sm" ? <Icon name="more" size="sm" /> : <Icon name="more" />, disabled }}
      items={items}
    />
  );
}

function FilterMenu({ name, icon, count, shown, items, multiple, size, initialFocus }: FilterMenuProps) {
  const { t } = useT();
  return (
    <DropdownMenu
      multiple={multiple}
      name={name}
      trigger={{ label: <span>{shown ?? (count ? t("filter.selected", { name, n: count }) : name)}</span>, icon, active: count > 0, ...(size ? { size } : {}) }}
      items={items}
      initialFocus={initialFocus}
    />
  );
}

function DropdownMenu({ trigger, items, name, align = "start", multiple, onSelect, className, initialFocus = "first" }: DropdownMenuProps) {
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const chip = trigger.variant === "chip";
  const id = useId();
  const triggerId = `${id}-trigger`;
  const rows = () => Array.from(list.current?.querySelectorAll<HTMLElement>(".menu-item") ?? []);
  const shut = useRef(() => setOpen(false)).current;
  /* Decided when the menu opens (not while it is open), so the list is not swapped between two parents under the focus. */
  const [floating, setFloating] = useState(false);
  const show = () => {
    setFloating(insideClip(wrap.current) || outOfSight(list.current));
    setOpen(true);
  };
  /* A floating list is put at its trigger once it is measured: under it (above it if there is no room, over it if there is none there either), its right edge on the trigger's for `end`;
     never taller than the window (`dvh`: what a phone's own bars leave free): a longer list scrolls inside itself, and the page stays where it is;
     it follows the trigger when anything scrolls and when the window changes size. */
  const place = useCallback(() => {
    const el = list.current;
    const b = button.current;
    if (!el || !b) return;
    const r = b.getBoundingClientRect();
    const { width, height } = el.getBoundingClientRect();
    const left = align === "end" ? r.right - width : r.left;
    const below = r.bottom + 4;
    const top = below + height + MARGIN <= window.innerHeight ? below : r.top - 4 - height > MARGIN ? r.top - 4 - height : Math.max(MARGIN, window.innerHeight - height - MARGIN);
    el.style.left = `${Math.max(MARGIN, Math.min(left, window.innerWidth - width - MARGIN))}px`;
    el.style.top = `${top}px`;
    el.style.overscrollBehavior = el.scrollHeight > el.clientHeight ? "contain" : ""; // at its end the wheel does not go on with the page; over a list that is whole it does
    el.style.visibility = "visible";
  }, [align]);
  useLayoutEffect(() => {
    if (open && floating) place();
  }, [open, floating, place]);
  useEffect(() => {
    if (!open || !floating) return;
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [open, floating, place]);
  useEffect(() => {
    if (open) claimOpen(shut);
    else {
      releaseOpen(shut);
      setFloating(false); // back in its place, where the next opening measures it
    }
    return () => releaseOpen(shut);
  }, [open, shut]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => !wrap.current?.contains(e.target as Node) && !list.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);
  /* Focus enters the menu when it opens. */
  useEffect(() => {
    if (!open) return;
    const all = rows();
    const checked = initialFocus === "checked" ? all.find((r) => r.getAttribute("aria-checked") === "true") : undefined;
    (checked ?? all[0])?.focus();
  }, [open, initialFocus]);

  /* Opening moved nothing, so going back to the trigger moves nothing either, unless somebody scrolled it out of the window. */
  const back = () => {
    const at = button.current?.getBoundingClientRect();
    button.current?.focus({ preventScroll: !!at && at.top >= 0 && at.bottom <= window.innerHeight });
  };
  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) back();
  };
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape" && open) {
      e.preventDefault();
      e.stopPropagation();
      close(true);
      return;
    }
    if (e.key === "Tab" && open) {
      setOpen(false);
      if (floating && e.target !== button.current) { // the list stands at the end of the page: Tab goes on from the trigger, Shift+Tab to it, as from a list in its place
        back();
        if (e.shiftKey) e.preventDefault();
      }
      return;
    }
    const all = rows();
    const at = all.indexOf(document.activeElement as HTMLElement);
    if (e.target === button.current) {
      if (e.key === "ArrowDown" && !open && !trigger.disabled) {
        e.preventDefault();
        show();
      }
      return;
    }
    const move = (to: number) => {
      e.preventDefault();
      all[(to + all.length) % all.length]?.focus();
    };
    if (e.key === "ArrowDown") move(at + 1);
    else if (e.key === "ArrowUp") move(at - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(all.length - 1);
  };

  const menu = (
      <ul className={cx("menu", align === "end" && "menu-end")} id={id} role="menu" aria-label={name} aria-labelledby={name ? undefined : triggerId} hidden={!open} ref={list} style={floating ? { position: "fixed", left: 0, top: 0, right: "auto", visibility: "hidden", maxHeight: `calc(100dvh - ${2 * MARGIN}px)`, overflowY: "auto" } : undefined}>
        {items.map((item, i) => {
          if ("separator" in item) return <li className="menu-sep" role="separator" key={i} />;
          if ("group" in item)
            return (
              <li className="menu-label" role="presentation" key={i}>
                {item.group}
              </li>
            );
          return (
            <li role="none" key={item.value ?? i}>
              <button
                type="button"
                className={cx("menu-item", item.danger && "is-danger")}
                role={item.checked === undefined ? "menuitem" : multiple ? "menuitemcheckbox" : "menuitemradio"}
                aria-checked={item.checked}
                aria-disabled={item.disabled || undefined}
                tabIndex={-1}
                onClick={() => {
                  if (item.disabled) return;
                  item.onSelect?.();
                  onSelect?.(item);
                  if (!multiple) close(true);
                }}
              >
                {item.icon}
                {item.label}
                {item.hint ? <span className="menu-hint">{item.hint}</span> : null}
              </button>
            </li>
          );
        })}
      </ul>
  );

  return (
    <div className={cx("menu-wrap", className)} ref={wrap} onKeyDown={onKeyDown}>
      {chip ? (
        <button
          ref={button}
          id={triggerId}
          type="button"
          className={cx("chip chip-menu", trigger.tone && CHIP_TONE[trigger.tone], trigger.className)}
          {...Object.fromEntries(Object.entries(trigger.data ?? {}).map(([k, v]) => [`data-${k}`, v]))}
          aria-haspopup="menu"
          aria-controls={id}
          aria-expanded={open}
          aria-label={trigger.ariaLabel}
          aria-disabled={trigger.disabled || undefined}
          onClick={() => !trigger.disabled && (open ? setOpen(false) : show())}
        >
          {trigger.icon}
          {trigger.label}
          <Icon name="chevron-down" className="menu-caret" />
        </button>
      ) : (
        <Button
          ref={button}
          id={triggerId}
          size={trigger.size ?? "sm"}
          variant={trigger.variant as ButtonVariant | undefined}
          icon={trigger.iconOnly && trigger.caret ? <>{trigger.icon}<Icon name="chevron-down" className="menu-caret" /></> : trigger.icon}
          className={trigger.className}
          {...Object.fromEntries(Object.entries(trigger.data ?? {}).map(([k, v]) => [`data-${k}`, v]))}
          {...(trigger.iconOnly ? { iconOnly: true as const, "aria-label": trigger.ariaLabel } : { "aria-label": trigger.ariaLabel })}
          aria-haspopup="menu"
          aria-controls={id}
          expanded={open}
          data-active={trigger.active ? "" : undefined}
          onClick={() => (open ? setOpen(false) : show())}
        >
          {trigger.label}
          {trigger.caret && !trigger.iconOnly ? <Icon name="chevron-down" className="menu-caret" /> : null}
        </Button>
      )}
      {floating ? (open ? createPortal(menu, wrap.current?.closest("dialog") ?? document.body) : null) : menu}
    </div>
  );
}

/* -- combobox variant --------------------------------------------------------------------------------------------- */

type MenuRow = Extract<MenuItem, { label: string }>;
const rowId = (r: MenuRow) => r.value ?? r.label;

function ComboboxMenu({ field, text, onText, items, status, busy, name, multiple, className, search }: ComboboxMenuProps) {
  const rows = items.filter((i): i is MenuRow => "label" in i);
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const wrap = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLUListElement>(null);
  /* Enter was pressed while the rows were not the answer yet. */
  const wanted = useRef(false);
  const id = useId();
  const which = rows.map(rowId).join("\n");
  const expanded = open && rows.length > 0;
  /* The active row, or -1 while the rows are not the answer. */
  const at = busy ? -1 : Math.min(active, rows.length - 1);

  const choose = (row: MenuRow) => {
    row.onSelect?.();
    if (!multiple) setOpen(false);
  };
  /* Other rows: the first one is the active one again. */
  useEffect(() => setActive(0), [which]);
  useEffect(() => {
    if (busy || !wanted.current) return;
    wanted.current = false;
    if (open && rows[0]) choose(rows[0]);
    // Only the arrival of the answer chooses; `rows` and `choose` are those of that render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy, which]);
  useEffect(() => {
    if (expanded) list.current?.querySelector<HTMLElement>("[data-active]")?.scrollIntoView?.({ block: "nearest" });
  }, [expanded, at, which]);

  const close = () => {
    wanted.current = false;
    setOpen(false);
  };
  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!expanded) return setOpen(true);
      if (!busy) setActive((at + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length);
    } else if (e.key === "Enter") {
      if (!open) return;
      e.preventDefault();
      if (busy) wanted.current = true;
      else if (rows[at]) choose(rows[at]);
    } else if (e.key === "Escape") {
      if (!open || !(rows.length || status || search?.note)) {
        if (search?.clearOnEscape && text) {
          e.preventDefault();
          e.stopPropagation();
          onText("");
        } else if (search?.onEscape) {
          e.preventDefault();
          e.stopPropagation();
          search.onEscape();
        }
        return;
      }
      e.preventDefault();
      e.stopPropagation();
      close();
    } else if (e.key === "Tab") close();
  };

  return (
    <div className={cx("menu-wrap menu-combobox", search && "menu-search", className)} data-wide={search?.wide ? "" : undefined} ref={wrap} onBlur={(e) => !wrap.current?.contains(e.relatedTarget as Node | null) && close()}>
      <Field
        {...field}
        inline={field.hideLabel}
        role="combobox"
        aria-expanded={expanded}
        aria-controls={id}
        aria-autocomplete="list"
        aria-activedescendant={expanded && at >= 0 ? `${id}-${at}` : undefined}
        autoComplete="off"
        value={text}
        onChange={(e) => {
          wanted.current = false;
          onText(e.target.value);
          setOpen(true);
        }}
        onClick={() => setOpen(true)}
        onKeyDown={onKeyDown}
      />
      {search && busy ? <span className="spinner field-busy" role="status" aria-label={search.busyLabel} /> : null}
      {/* A press on a row must not take the focus out of the field. */}
      <ul className="menu" id={id} role="listbox" aria-label={name} aria-multiselectable={multiple || undefined} aria-busy={busy || undefined} hidden={!expanded} ref={list} onMouseDown={(e) => e.preventDefault()}>
        {(() => {
          /* The search variant's group labels are a `role="group"` around their rows (ARIA 1.2: a listbox may own groups of
             options), named by `aria-label`; the `li` around it is `none` because axe allows no `group` role on an `li`; the drawn label is hidden from assistive tech so it is read once, as the group.
             The ids stay on the options, so `aria-activedescendant` is unchanged. Rows before any label stay plain. */
          let at_ = -1;
          const option = (row: MenuRow) => {
            const i = ++at_;
            return (
              <li
                key={rowId(row)}
                id={`${id}-${i}`}
                role="option"
                className="menu-item"
                aria-selected={multiple ? !!row.checked : i === at}
                aria-disabled={busy || undefined}
                data-active={i === at ? "" : undefined}
                data-checked={row.checked ? "" : undefined}
                data-exact={row.exact ? "" : undefined}
                onMouseMove={() => !busy && i !== at && setActive(i)}
                onClick={() => !busy && choose(row)}
              >
                {row.icon}
                <span className="menu-text">{row.label}</span>
                {row.hint ? <span className="menu-hint">{row.hint}</span> : null}
                {row.trail}
              </li>
            );
          };
          const out: ReactNode[] = [];
          let open_: { label: string; rows: MenuRow[] } | null = null;
          const close = () => {
            if (!open_) return;
            const g = open_;
            out.push(
              <li key={`g-${g.label}`} role="none" className="menu-group-wrap">
                <div role="group" aria-label={g.label} className="menu-group">
                  <span className="menu-label" aria-hidden="true">{g.label}</span>
                  <ul role="none" className="menu-group-rows">{g.rows.map(option)}</ul>
                </div>
              </li>,
            );
            open_ = null;
          };
          items.forEach((item) => {
            if (!("label" in item)) {
              if (search && "group" in item) {
                close();
                open_ = { label: item.group, rows: [] };
              }
              return;
            }
            if (open_) open_.rows.push(item);
            else out.push(option(item));
          });
          close();
          return out;
        })()}
        {search?.foot ? <li className="menu-foot" role="presentation">{search.foot}</li> : null}
      </ul>
      {search?.note && open && !rows.length ? (
        <div className="menu menu-note" role={search.error ? "alert" : "status"} data-state={search.error ? "error" : undefined}>
          {search.note}
        </div>
      ) : null}
      <div className={open && !rows.length && status && !search?.note ? "menu menu-note" : "sr-only"} role="status">
        {open && !(search?.note && !rows.length) ? status : null}
      </div>
    </div>
  );
}

/* -- strips variant ----------------------------------------------------------------------------------------------- */

const HOVER_OPEN_MS = 120;
const HOVER_CLOSE_MS = 220;

function StripsMenu({ button, items, name, note, foot, onOpenChange }: StripsMenuProps) {
  const [open, setOpenState] = useState(false);
  const [pos, setPos] = useState<{ left: number; top: number; width: number } | null>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const timer = useRef(0);
  /* How it was opened: a click (or Enter) keeps it open until the next click, hover and focus close it when they leave. */
  const how = useRef<"hover" | "focus" | "click">("hover");
  const intoList = useRef(false);
  /* Giving the focus back to the button (Escape, a chosen strip) must not open the list again. */
  const quiet = useRef(false);
  const id = useId();
  const rows = () => Array.from(pop.current?.querySelectorAll<HTMLElement>(".menu-item") ?? []);
  const shown = useRef(false);
  const changed = useRef(onOpenChange);
  useEffect(() => { changed.current = onOpenChange; }, [onOpenChange]);
  const apply = useRef((next: boolean) => {
    if (shown.current === next) return;
    shown.current = next;
    setOpenState(next);
    changed.current?.(next);
  }).current;
  const me = useRef(() => apply(false)).current;
  const setOpen = useCallback((next: boolean) => {
    window.clearTimeout(timer.current);
    if (next) {
      claimOpen(me);
    } else releaseOpen(me);
    apply(next);
  }, [apply, me]);
  useEffect(() => () => releaseOpen(me), [me]);
  const later = (next: boolean, ms: number) => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setOpen(next), ms);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);

  /* Under the button, as wide as the strips need, inside the viewport; above it when there is no room below. */
  const place = useCallback(() => {
    const b = btn.current;
    const el = pop.current;
    if (!b || !el) return setPos(null);
    const r = b.getBoundingClientRect();
    const width = Math.min(28 * 16, window.innerWidth - 2 * MARGIN);
    const height = el.getBoundingClientRect().height;
    const below = r.bottom + 4;
    const top = below + height + MARGIN > window.innerHeight && r.top - 4 - height > MARGIN ? r.top - 4 - height : below;
    setPos({ left: Math.max(MARGIN, Math.min(r.left, window.innerWidth - width - MARGIN)), top, width });
  }, []);
  useLayoutEffect(() => {
    place();
  }, [open, items.length, note, foot, place]);
  useEffect(() => {
    if (!open) return;
    const outside = (e: Event) => !pop.current?.contains(e.target as Node) && !btn.current?.contains(e.target as Node);
    const press = (e: Event) => outside(e) && setOpen(false);
    const own = scrollGuard(() => {
      const r = btn.current?.getBoundingClientRect(); // measured now, so it already includes the scroll
      return !!r && r.bottom > 0 && r.top < window.innerHeight && r.right > 0 && r.left < window.innerWidth;
    }, place);
    const scroll = (e: Event) => outside(e) && !own(e) && setOpen(false);
    const shut = () => setOpen(false);
    document.addEventListener("mousedown", press);
    window.addEventListener("scroll", scroll, true);
    window.addEventListener("resize", shut);
    window.addEventListener("blur", shut);
    return () => {
      document.removeEventListener("mousedown", press);
      window.removeEventListener("scroll", scroll, true);
      window.removeEventListener("resize", shut);
      window.removeEventListener("blur", shut);
    };
  }, [open, setOpen, place]);
  /* Focus enters the list when it was asked for (Enter, click, ArrowDown) and the rows are there. */
  useEffect(() => {
    if (open && intoList.current && rows().length) {
      intoList.current = false;
      rows()[0]?.focus();
    }
  });

  const close = (refocus: boolean) => {
    setOpen(false);
    if (!refocus) return;
    quiet.current = true;
    btn.current?.focus();
    quiet.current = false;
  };
  const ask = () => {
    intoList.current = true;
    how.current = "click";
    setOpen(true);
    rows()[0]?.focus();
  };
  const onButtonKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      ask();
    } else if (e.key === "Escape" && open) {
      e.preventDefault();
      e.stopPropagation();
      close(true);
    } else if (e.key === "Tab" && open) setOpen(false);
  };
  const onListKey = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      return close(true);
    }
    if (e.key === "Tab") {
      e.preventDefault();
      return close(true);
    }
    const all = rows();
    const at = all.indexOf(document.activeElement as HTMLElement);
    const move = (to: number) => {
      e.preventDefault();
      all[(to + all.length) % all.length]?.focus();
    };
    if (e.key === "ArrowDown") move(at + 1);
    else if (e.key === "ArrowUp") move(at - 1);
    else if (e.key === "Home") move(0);
    else if (e.key === "End") move(all.length - 1);
  };
  const hold = () => window.clearTimeout(timer.current);
  const leave = () => how.current !== "click" && later(false, HOVER_CLOSE_MS);

  return (
    <>
      <button
        ref={btn}
        type="button"
        className={cx("menu-dot", button.className)}
        aria-label={button.ariaLabel}
        aria-haspopup="menu"
        aria-controls={id}
        aria-expanded={open}
        aria-disabled={button.disabled || undefined}
        onMouseEnter={() => {
          if (button.disabled) return;
          if (!open) how.current = "hover";
          if (!open) later(true, HOVER_OPEN_MS);
          else hold();
        }}
        onMouseLeave={leave}
        onFocus={(e) => {
          if (quiet.current || button.disabled || !e.currentTarget.matches(":focus-visible") || open) return;
          how.current = "focus";
          setOpen(true);
        }}
        onBlur={(e) => {
          if (how.current === "focus" && !pop.current?.contains(e.relatedTarget as Node)) setOpen(false);
        }}
        onClick={() => {
          if (button.disabled) return;
          if (open && how.current === "click") return close(false);
          ask();
        }}
        onKeyDown={onButtonKey}
      >
        {button.icon}
        <span className="menu-dot-n">{button.label}</span>
      </button>
      {open
        ? createPortal(
            <div
              ref={pop}
              className="menu menu-strips"
              style={pos ? { left: pos.left, top: pos.top, width: pos.width } : { left: 0, top: 0, opacity: 0, pointerEvents: "none" }}
              onKeyDown={onListKey}
              onMouseEnter={hold}
              onMouseLeave={leave}
            >
              {items.length ? (
                <ul role="menu" aria-label={name} id={id}>
                  {items.map((item, n) =>
                    "label" in item ? (
                      <li role="none" key={item.value ?? n}>
                        <button type="button" className="menu-item" role="menuitem" tabIndex={-1} onClick={() => { item.onSelect?.(); close(false); }}>
                          <span className="menu-text">{item.label}</span>
                          {item.hint ? <span className="menu-hint">{item.hint}</span> : null}
                          {item.trail}
                        </button>
                      </li>
                    ) : null,
                  )}
                </ul>
              ) : null}
              {note && !items.length ? <div className="menu-note" role="status" id={id}>{note}</div> : null}
              {foot && items.length ? <div className="menu-foot">{foot}</div> : null}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

/* -- context variant ---------------------------------------------------------------------------------------------- */

const MARGIN = 8;
const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP = 8;
type Point = { x: number; y: number };

/* State and event handlers that open a ContextMenu from an element: right click, the ContextMenu key / Shift+F10 on the
   focused element, and a touch long press. Spread `bind` on the element; render <Menu trigger="context" at={at} .../> as its
   sibling (not inside a link). Events that come from the menu itself (a portal) are ignored. */
export function useContextMenu() {
  const [at, setAt] = useState<Point | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const press = useRef<{ timer: number; x: number; y: number } | null>(null);
  const touched = useRef(false);
  const swallowClick = useRef(false);
  const own = (e: { currentTarget: Element; target: EventTarget }) => e.currentTarget.contains(e.target as Node);

  const cancelPress = useCallback(() => {
    if (press.current) window.clearTimeout(press.current.timer);
    press.current = null;
  }, []);
  const openAt = (el: HTMLElement, p: Point) => {
    opener.current = el;
    setAt(p);
  };
  const onClose = useCallback((refocus: boolean) => {
    setAt(null);
    if (refocus && opener.current?.isConnected) opener.current.focus();
  }, []);
  useEffect(() => cancelPress, [cancelPress]);

  const bind = {
    onContextMenu: (e: ReactMouseEvent<HTMLElement>) => {
      if (!own(e)) return;
      e.preventDefault();
      if (touched.current) swallowClick.current = true;
      openAt(e.currentTarget, { x: e.clientX, y: e.clientY });
    },
    onKeyDown: (e: KeyboardEvent<HTMLElement>) => {
      if (!own(e) || !(e.key === "ContextMenu" || (e.shiftKey && e.key === "F10"))) return;
      e.preventDefault();
      const r = e.currentTarget.getBoundingClientRect();
      openAt(e.target as HTMLElement, { x: r.left + Math.min(24, r.width / 2), y: r.bottom - 8 });
    },
    onPointerDown: (e: ReactPointerEvent<HTMLElement>) => {
      swallowClick.current = false; /* a new touch is a new gesture: a tap after a long press follows the link */
      touched.current = e.pointerType === "touch";
      if (!own(e) || e.pointerType !== "touch") return;
      cancelPress();
      const el = e.currentTarget;
      const p = { x: e.clientX, y: e.clientY };
      press.current = {
        ...p,
        timer: window.setTimeout(() => {
          press.current = null;
          swallowClick.current = true;
          openAt(el, p);
        }, LONG_PRESS_MS),
      };
    },
    onPointerMove: (e: ReactPointerEvent<HTMLElement>) => {
      const p = press.current;
      if (p && Math.hypot(e.clientX - p.x, e.clientY - p.y) > LONG_PRESS_SLOP) cancelPress();
    },
    onPointerUp: cancelPress,
    onPointerCancel: cancelPress,
    /* The finger lifting after a long press must not follow the card's link. */
    onClickCapture: (e: ReactMouseEvent<HTMLElement>) => {
      if (!swallowClick.current) return;
      swallowClick.current = false;
      e.preventDefault();
      e.stopPropagation();
    },
  };
  return { at, onClose, bind };
}

/* CL-130 / CL-99: opening a menu on an anchor that is partly below the fold makes the browser scroll it into view (about 8 px), and
   that scroll must not close the menu it came with. `scrollGuard()` is called when a menu opens and returns a test for its scroll
   events: a scroll is ignored in the first `OPEN_GRACE_MS` (an event can come later than one frame under load) and, for the page itself,
   while the page has moved by no more than `SCROLL_SLACK_PX` from where it was at open and the anchor is still on screen. Anything
   else (a real scroll, a nested scroller later on) still closes the menu. */
const OPEN_GRACE_MS = 300;
const SCROLL_SLACK_PX = 24;
function scrollGuard(anchorOnScreen: (dx: number, dy: number) => boolean, reanchor: (dx: number, dy: number) => void) {
  const openedAt = performance.now();
  const [x0, y0] = [window.scrollX, window.scrollY];
  return (e: Event) => {
    const page = e.target === document;
    const [dx, dy] = [window.scrollX - x0, window.scrollY - y0];
    const early = performance.now() - openedAt < OPEN_GRACE_MS;
    const ignored = early || (page && Math.abs(dx) <= SCROLL_SLACK_PX && Math.abs(dy) <= SCROLL_SLACK_PX && anchorOnScreen(dx, dy));
    /* A menu is fixed to the screen, so a scroll it ignores would strand it away from its anchor: it is moved back next to it. */
    if (ignored && page) reanchor(dx, dy);
    return ignored;
  };
}
const inViewport = (x: number, y: number) => x >= 0 && y >= 0 && x <= window.innerWidth && y <= window.innerHeight;

const FOCUSABLE = ".menu-item, .menu-input, .menu-submit";

/* A scroll or resize caused by the on-screen keyboard while typing in the form must not close the menu. */
const typing = (root: HTMLElement | null) => !!root && root.contains(document.activeElement) && !!document.activeElement?.matches(".menu-input, .menu-submit");

function ContextMenu({ at, onClose, items, form, name }: ContextMenuProps) {
  const root = useRef<HTMLDivElement>(null);
  const [sub, setSub] = useState<number | null>(null);
  const [pos, setPos] = useState<Point | null>(null);
  const [drift, setDrift] = useState<Point>({ x: 0, y: 0 }); // how far an ignored page scroll moved the point the menu opened at
  const id = useId();
  const rows = () => Array.from(root.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? []).filter((r) => !r.closest("[hidden]") && !(r as HTMLButtonElement).disabled);

  useEffect(() => {
    setSub(null);
    setDrift({ x: 0, y: 0 });
  }, [at]);
  /* Keep the menu inside the viewport: measured after it renders, again when a submenu changes its height. */
  useLayoutEffect(() => {
    const el = root.current;
    if (!at || !el) return setPos(null);
    const { width, height } = el.getBoundingClientRect();
    setPos({
      x: Math.max(MARGIN, Math.min(at.x - drift.x, window.innerWidth - width - MARGIN)),
      y: Math.max(MARGIN, Math.min(at.y - drift.y, window.innerHeight - height - MARGIN)),
    });
  }, [at, sub, drift]);
  useEffect(() => {
    if (at && pos) rows()[0]?.focus();
    // Focus enters once, when the menu first has its place.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [at, pos === null]);
  useEffect(() => {
    if (!at) return;
    const outside = (e: Event) => !root.current?.contains(e.target as Node);
    const press = (e: Event) => outside(e) && onClose(false);
    const own = scrollGuard((dx, dy) => inViewport(at.x - dx, at.y - dy), (dx, dy) => setDrift((d) => (d.x === dx && d.y === dy ? d : { x: dx, y: dy })));
    const scroll = (e: Event) => outside(e) && !typing(root.current) && !own(e) && onClose(false);
    const resize = () => !typing(root.current) && onClose(false);
    const blur = () => onClose(false);
    document.addEventListener("mousedown", press);
    window.addEventListener("blur", blur);
    window.addEventListener("resize", resize);
    window.addEventListener("scroll", scroll, true);
    return () => {
      document.removeEventListener("mousedown", press);
      window.removeEventListener("blur", blur);
      window.removeEventListener("resize", resize);
      window.removeEventListener("scroll", scroll, true);
    };
  }, [at, onClose]);

  if (!at) return null;

  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const inInput = (e.target as HTMLElement).classList.contains("menu-input");
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      const inSub = (e.target as HTMLElement).closest<HTMLElement>(".menu-sub");
      if (inSub) {
        /* Escape inside a submenu folds only that submenu and gives the focus back to its row; the next Escape closes the menu. */
        setSub(null);
        inSub.closest("li.menu-has-sub")?.querySelector<HTMLElement>(":scope > .menu-item")?.focus();
        return;
      }
      onClose(true);
      return;
    }
    if (e.key === "Tab") {
      onClose(false);
      return;
    }
    const all = rows();
    const at0 = all.indexOf(document.activeElement as HTMLElement);
    const move = (to: number) => {
      e.preventDefault();
      all[(to + all.length) % all.length]?.focus();
    };
    const row = (e.target as HTMLElement).closest<HTMLElement>(".menu-item");
    if (e.key === "ArrowDown") move(at0 + 1);
    else if (e.key === "ArrowUp") move(at0 - 1);
    else if (!inInput && e.key === "Home") move(0);
    else if (!inInput && e.key === "End") move(all.length - 1);
    else if (e.key === "ArrowRight" && row?.getAttribute("aria-haspopup") === "menu") {
      e.preventDefault();
      const i = Number(row.dataset.sub);
      if (sub !== i) setSub(i);
      requestAnimationFrame(() => row.parentElement?.querySelector<HTMLElement>(".menu-sub .menu-item")?.focus());
    } else if (e.key === "ArrowLeft" && row?.closest(".menu-sub")) {
      e.preventDefault();
      const parent = row.closest("li.menu-has-sub")?.querySelector<HTMLElement>(":scope > .menu-item");
      setSub(null);
      parent?.focus();
    } else if (e.key === "ArrowLeft" && row?.getAttribute("aria-haspopup") === "menu" && sub !== null) {
      e.preventDefault();
      setSub(null);
    }
  };

  const renderItem = (item: MenuItem, i: number): ReactNode => {
    if ("separator" in item) return <li className="menu-sep" role="separator" key={i} />;
    if ("group" in item)
      return (
        <li className="menu-label" role="presentation" key={i}>
          {item.group}
        </li>
      );
    if (item.submenu) {
      const open = sub === i;
      return (
        <li role="none" className="menu-has-sub" key={i}>
          <button
            type="button"
            className="menu-item"
            role="menuitem"
            data-sub={i}
            aria-haspopup="menu"
            aria-expanded={open}
            aria-controls={`${id}-sub-${i}`}
            tabIndex={-1}
            onClick={() => setSub(open ? null : i)}
          >
            {item.icon}
            {item.label}
          </button>
          <ul className="menu-sub" id={`${id}-sub-${i}`} role="menu" aria-label={item.label} hidden={!open}>
            {item.submenu.map(renderItem)}
          </ul>
        </li>
      );
    }
    return (
      <li role="none" key={item.value ?? i}>
        <button
          type="button"
          className={cx("menu-item", item.danger && "is-danger")}
          role={item.checked === undefined ? "menuitem" : item.keepOpen ? "menuitemcheckbox" : "menuitemradio"}
          aria-checked={item.checked}
          aria-disabled={item.disabled || undefined}
          tabIndex={-1}
          onClick={() => {
            if (item.disabled) return;
            item.onSelect?.();
            if (!item.keepOpen) onClose(true);
          }}
        >
          {item.icon}
          {item.label}
          {item.hint ? <span className="menu-hint">{item.hint}</span> : null}
        </button>
      </li>
    );
  };

  return createPortal(
    <div
      ref={root}
      className="menu menu-context"
      style={{ left: pos?.x ?? at.x, top: pos?.y ?? at.y, visibility: pos ? undefined : "hidden" }}
      onKeyDown={onKeyDown}
      onContextMenu={(e) => e.preventDefault()}
    >
      <ul role="menu" aria-label={name}>
        {items.map(renderItem)}
      </ul>
      {form ? <ContextForm {...form} onDone={() => onClose(true)} /> : null}
    </div>,
    document.body,
  );
}

function ContextForm({ label, placeholder, submitLabel, onSubmit, onDone }: MenuForm & { onDone: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!text.trim() || busy) return;
    setBusy(true);
    const ok = await onSubmit(text);
    setBusy(false);
    if (ok) onDone();
  };
  return (
    <div role="group" aria-label={label}>
      <form className="menu-field" onSubmit={(e) => void submit(e)}>
        <Field
          size="sm"
          label={label}
          hideLabel
          placeholder={placeholder}
          value={text}
          controlClassName="menu-input"
          autoComplete="off"
          onChange={(e) => setText(e.target.value)}
        />
        <Button size="sm" variant="primary" type="submit" className="menu-submit" disabled={busy || !text.trim()}>
          {submitLabel}
        </Button>
      </form>
    </div>
  );
}
