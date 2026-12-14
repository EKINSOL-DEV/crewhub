/* The keyboard shortcuts (CL-15): ONE registry, so a shortcut is one line here and the Help overview renders from
   it. Plus the matcher that turns key events into "run this" / "wait for the next key" / "not ours".

   The rules, so nothing clashes with the browser, the OS or Omarchy (Super-key combos are Omarchy's):
   - never with Ctrl, Meta (Super) or Alt held: those belong to the browser, the OS and the window manager;
   - never while composing text (IME), on a key repeat, or when somebody already handled the event;
   - a letter must be typed without Shift (CapsLock is fine); a symbol such as `?` may use Shift;
   - a two-key sequence (`g` then `d`) times out after `SEQUENCE_MS` and any other key cancels it; while it waits the host
     shows the possible next keys (`next`). */

export type ShortcutGroup = "go" | "create" | "board" | "ticket" | "general";

/** Where a shortcut works, told to the reader of the overview; `undefined` = everywhere. */
export type ShortcutScope = "board" | "ticket";

/** What a shortcut can ask the app to do. The host (`components/ShortcutHost`) implements it. */
export interface ShortcutActions {
  go: (path: string) => void;
  newTicket: () => void;
  focusSearch: () => void;
  focusProjects: () => void;
  openHelp: () => void;
  /** A page-registered handler (`useShortcutHandler`): reply, status, assignee, edit. No handler = nothing happens. */
  handle: (id: "reply" | "status" | "assignee" | "edit") => void;
}

export interface Shortcut {
  id: string;
  /** Sequence to press, e.g. `["g", "d"]`. For a documented-only entry (`run` absent) these are display tokens. */
  keys: readonly string[];
  group: ShortcutGroup;
  /** i18n key of the description. */
  label: string;
  scope?: ShortcutScope;
  /** Absent: the key is handled where it lives (board arrows, Alt+arrows, Ctrl+Enter); the overview only lists it. */
  run?: (a: ShortcutActions) => void;
}

export const SHORTCUTS: readonly Shortcut[] = [
  { id: "go-dashboard", keys: ["g", "d"], group: "go", label: "shortcuts.goDashboard", run: (a) => a.go("/") },
  { id: "go-waiting", keys: ["g", "w"], group: "go", label: "shortcuts.goWaiting", run: (a) => a.go("/waiting") },
  { id: "go-team", keys: ["g", "t"], group: "go", label: "shortcuts.goTeam", run: (a) => a.go("/team") },
  { id: "go-projects", keys: ["g", "p"], group: "go", label: "shortcuts.goProjects", run: (a) => a.focusProjects() },
  { id: "new-ticket", keys: ["c"], group: "create", label: "shortcuts.newTicket", run: (a) => a.newTicket() },
  { id: "search", keys: ["/"], group: "general", label: "shortcuts.search", run: (a) => a.focusSearch() },
  { id: "help", keys: ["?"], group: "general", label: "shortcuts.help", run: (a) => a.openHelp() },
  { id: "board-select", keys: ["↑", "↓", "←", "→"], group: "board", label: "shortcuts.boardSelect", scope: "board" },
  { id: "board-open", keys: ["Enter"], group: "board", label: "shortcuts.boardOpen", scope: "board" },
  { id: "board-move", keys: ["Alt", "↑ ↓ ← →"], group: "board", label: "shortcuts.boardMove", scope: "board" },
  { id: "ticket-reply", keys: ["r"], group: "ticket", label: "shortcuts.reply", scope: "ticket", run: (a) => a.handle("reply") },
  { id: "ticket-status", keys: ["s"], group: "ticket", label: "shortcuts.status", scope: "ticket", run: (a) => a.handle("status") },
  { id: "ticket-assignee", keys: ["a"], group: "ticket", label: "shortcuts.assignee", scope: "ticket", run: (a) => a.handle("assignee") },
  { id: "ticket-edit", keys: ["e"], group: "ticket", label: "shortcuts.edit", scope: "ticket", run: (a) => a.handle("edit") },
  { id: "send", keys: ["Ctrl", "Enter"], group: "ticket", label: "shortcuts.send", scope: "ticket" },
];

export const GROUP_ORDER: readonly ShortcutGroup[] = ["go", "create", "general", "board", "ticket"];
/* While the hint panel is showing the sequence lives 3 s (the panel drains a bar over exactly this time). */
export const SEQUENCE_MS = 3000;

export interface KeyLike {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  isComposing?: boolean;
  repeat?: boolean;
  defaultPrevented?: boolean;
}

/** The key as the registry spells it, or null when this event can never be a shortcut. */
export function keyOf(e: KeyLike): string | null {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.repeat || e.defaultPrevented) return null;
  if (e.key === "Process" || e.key === "Dead" || e.key === "Unidentified") return null; // IME, dead keys
  if (e.key.length !== 1) return null; // Enter, Escape, arrows, F-keys, Shift itself...
  if (/\p{L}/u.test(e.key)) return e.shiftKey ? null : e.key.toLowerCase(); // CapsLock still works
  return e.key;
}

export type Match = { kind: "none" } | { kind: "pending" } | { kind: "run"; shortcut: Shortcut };

const startsWith = (keys: readonly string[], prefix: readonly string[]) => prefix.every((k, i) => keys[i] === k);

/** A matcher with its own memory of a half-typed sequence. `now` is injectable for tests. */
export function createMatcher(list: readonly Shortcut[] = SHORTCUTS, now: () => number = () => Date.now()) {
  const active = list.filter((s) => s.run);
  let prefix: string[] = [];
  let since = 0;
  const reset = () => {
    prefix = [];
  };
  return {
    reset,
    get pending() {
      return prefix.length > 0;
    },
    /** The keys typed so far of a half-typed sequence. */
    get prefix(): readonly string[] {
      return prefix;
    },
    /** The shortcuts a half-typed sequence can still become, in registry order. */
    get next(): Shortcut[] {
      return prefix.length === 0 ? [] : active.filter((s) => s.keys.length > prefix.length && startsWith(s.keys, prefix));
    },
    press(e: KeyLike): Match {
      const key = keyOf(e);
      if (key === null) {
        // a modifier press must not cancel `g` (Shift is how `?` is typed); anything else that is not a plain key does
        if (!e.repeat && !["Shift", "CapsLock"].includes(e.key)) reset(); // a held key repeating changes nothing
        return { kind: "none" };
      }
      if (prefix.length > 0 && now() - since > SEQUENCE_MS) reset();
      const seq = [...prefix, key];
      const exact = active.find((s) => s.keys.length === seq.length && startsWith(s.keys, seq));
      if (exact) {
        reset();
        return { kind: "run", shortcut: exact };
      }
      if (active.some((s) => s.keys.length > seq.length && startsWith(s.keys, seq))) {
        prefix = seq;
        since = now();
        return { kind: "pending" };
      }
      reset();
      return { kind: "none" };
    },
  };
}

/** True when typing here means text: a field, the rich editor, a select, anything content-editable. */
export function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof Element)) return false;
  if ((el as HTMLElement).isContentEditable) return true;
  if (el.closest("textarea, select, [contenteditable=''], [contenteditable='true'], [role='textbox'], [role='searchbox'], [role='combobox']")) return true;
  const input = el.closest("input");
  return input !== null && !["button", "checkbox", "radio", "submit", "reset", "range", "image", "file", "color"].includes(input.type);
}

/** True inside an open menu or modal dialog: their own keys win (and the page behind is inert anyway). */
export function isOverlayTarget(el: EventTarget | null): boolean {
  return el instanceof Element && el.closest("[role='menu'], [role='listbox'], dialog[open]") !== null;
}
