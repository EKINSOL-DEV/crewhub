/* CL-949: Confirm on a request card works only after the whole card was in view: from its first line to its last, without a gap. A card that fits is ready at once.
   A text that was cut short must be open while it is read. Another text starts at the first line again.
   A place that cannot be measured is null: then a scroll of the person, or a click on the sentence, is enough.
   After a card came, left, or changed its text, every Confirm rests for a moment: a card can have come under a finger that was already on its way. And a press that began before that
   does not count, however long it lasts. */
import { useLayoutEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

const REST_MS = 1000;
const SLACK = 2; /* parts of a pixel, at any zoom */
type Rows = readonly { name: string; full?: string | null }[];
/** `times`: how often a card left or changed. `press`: the finger, button or key that is down, or was just now, with the `times` of when it went down. */
interface Moved { at: number; times: number; press: { times: number } | null; cards: Set<() => void>; /** the requests above a message field */ pinned: Set<string> }
const moves = new WeakMap<object, Moved>();
const movesOf = (app: object) => {
  let found = moves.get(app);
  if (!found) moves.set(app, (found = { at: -Infinity, times: 0, press: null, cards: new Set(), pinned: new Set() }));
  return found;
};
const move = (moved: Moved) => {
  moved.at = performance.now();
  moved.times += 1;
  for (const card of moved.cards) card();
};

/** Every box around the text that can cut it off: not the page itself, and nothing behind a window that floats over the page. */
function boxes(card: HTMLElement): HTMLElement[] {
  const found: HTMLElement[] = [];
  for (let el = card.parentElement; el && el !== document.body; el = el.parentElement) {
    const { overflowY, position } = getComputedStyle(el);
    if (overflowY && overflowY !== "visible") found.push(el);
    if (position === "fixed") break;
  }
  return found;
}

/** The box that scrolls the card; null when the page does. Not the card's own inside: in a chat over the whole window that has a scroll style too, and is as high as its text. */
function scroller(card: HTMLElement): HTMLElement | null {
  const own = card.closest(".request-card");
  return boxes(card).find((el) => !own?.contains(el) && /auto|scroll/.test(getComputedStyle(el).overflowY)) ?? null;
}

/** What of the window is left for the text: inside every box around it, or between the bars of the page. */
function roomOf(card: HTMLElement): { top: number; bottom: number } {
  const room = scroller(card) ? { top: 0, bottom: window.innerHeight } : pageRoom();
  for (const box of boxes(card)) {
    const { top, bottom } = box.getBoundingClientRect();
    Object.assign(room, { top: Math.max(room.top, top), bottom: Math.min(room.bottom, bottom) });
  }
  /* Enlarged with two fingers, the screen shows a part of the window. */
  const { visualViewport: screen } = window;
  return screen ? { top: Math.max(room.top, screen.offsetTop), bottom: Math.min(room.bottom, screen.offsetTop + screen.height) } : room;
}

/** Enlarged with two fingers so far that the lines run off the screen: then no line of it counts as seen, until the page is made smaller. */
function runsOff(card: HTMLElement | null): boolean {
  const { visualViewport: screen } = window, text = card?.getBoundingClientRect();
  if (!screen || screen.scale <= 1) return false;
  return !text || !(text.left >= screen.offsetLeft - SLACK && text.right <= screen.offsetLeft + screen.width + SLACK);
}

/** A page that scrolls itself runs on behind its bars: the room for its text starts under the lowest bar at the top and ends above the highest one at the bottom (CL-958). */
function pageRoom(): { top: number; bottom: number } {
  const room = { top: 0, bottom: window.innerHeight };
  for (const bar of document.querySelectorAll(".topbar, .appbar, .menu-tabs-stack, .menu-bar, .dock")) {
    const { top, bottom, height } = bar.getBoundingClientRect();
    if (height === 0 || bottom <= 0 || top >= window.innerHeight) continue;
    if (bar.matches(".menu-bar, .dock")) room.bottom = Math.min(room.bottom, top);
    else if (top <= room.top + SLACK) room.top = Math.max(room.top, bottom);
  }
  return room;
}

const STEP = { x: 48, y: 16 }; /* narrower than anything worth a look that can lie there, and lower than any line of the text */
/** How far the text is free from `from` on (pixels of the window), before something else lies over it: a bar of any page, a notice, a menu. The browser says what is there; the card's own buttons are measured apart. */
function freeTo(card: HTMLElement, from: number, to: number): number {
  if (typeof document.elementFromPoint !== "function") return to;
  const own = card.closest(".request-card") ?? card, text = card.getBoundingClientRect();
  /* These two let every click through, so the browser does not name them. */
  const through = [...document.querySelectorAll(".card-float, .card-peek")].map((el) => el.getBoundingClientRect());
  for (let y = from, free = from, last = false; !last; free = y + 1, y += STEP.y) {
    last = y + 1 >= to - 1;
    const at = last ? to - 1 : y + 1;
    for (let x = text.left + 8; x < text.right; x = x < text.right - 8 ? Math.min(x + STEP.x, text.right - 8) : Infinity) {
      const el = document.elementFromPoint(x, at);
      const over = through.find((r) => x >= r.left && x <= r.right && at >= r.top && at <= r.bottom) ?? (el && !own.contains(el) && !el.contains(card) ? barOf(el, card).getBoundingClientRect() : null);
      if (over) return over.top > free && over.top <= at ? over.top : free;
    }
  }
  return to;
}
/** Where the next line can be put so that it and the most after it are seen: the highest place of the room with no bar over it. */
function freePlace(card: HTMLElement): { top: number; bottom: number } {
  const { left, right } = card.getBoundingClientRect(), room = roomOf(card), own = card.closest(".request-card") ?? card;
  if (typeof document.elementFromPoint !== "function") return room;
  let best = { top: room.top, bottom: room.top }, start = room.top;
  for (let y = room.top; y < room.bottom; y += STEP.y) {
    const el = document.elementFromPoint((left + right) / 2, y + 1), next = Math.min(y + STEP.y, room.bottom);
    if (el && !el.contains(card) && !own.contains(el) && /sticky|fixed/.test(getComputedStyle(barOf(el, card)).position)) start = next;
    else if (next - start > best.bottom - best.top) best = { top: start, bottom: next };
  }
  return best;
}

/** The bar that an icon or a word in it belongs to; not a layer around several of them that lets the clicks through. */
function barOf(el: Element, card: HTMLElement): Element {
  let bar = el;
  while (!/sticky|fixed/.test(getComputedStyle(bar).position) && bar.parentElement && !bar.parentElement.contains(card) && getComputedStyle(bar.parentElement).pointerEvents !== "none") bar = bar.parentElement;
  return bar;
}

interface View { from: number; to: number; end: number }
/** Which part of the card's text is in view, in pixels from its first line; null when that cannot be measured. */
function look(card: HTMLElement | null, end: HTMLElement | null, actions: HTMLElement | null): View | null {
  try {
    if (!card || !end || !actions) return null;
    const top = card.getBoundingClientRect().top, room = roomOf(card);
    /* Buttons that stick to the bottom of the box cover the lines behind them. On a wide card they stand beside the text and cover nothing. */
    const text = card.getBoundingClientRect(), buttons = actions.getBoundingClientRect();
    const beside = buttons.left >= text.right || buttons.right <= text.left;
    const below = Math.min(beside ? Infinity : buttons.top, room.bottom);
    const view = { from: room.top - top, to: below - top, end: end.getBoundingClientRect().bottom - top };
    if (card.checkVisibility?.() === false) return { from: 0, to: 0, end: Infinity };
    return Object.values(view).every(Number.isFinite) ? view : null;
  } catch {
    return null;
  }
}

/** A bar of buttons that would cover much of a low box (large letters on a phone) stands at the end of the card; otherwise it sticks. */
const covers = (card: HTMLElement | null, actions: HTMLElement | null) => {
  const box = card && scroller(card);
  return !!box && (actions?.offsetHeight ?? 0) > 0.4 * box.clientHeight;
};

/** A button that waits a moment after a card left or changed, because it can have come under the same finger. */
export function useRest(id: string, pinned: boolean) {
  const [rested, setRested] = useState(false);
  const moved = movesOf(useQueryClient());
  useLayoutEffect(() => {
    let timer = 0;
    const rest = () => {
      window.clearTimeout(timer);
      const left = moved.at + REST_MS - performance.now();
      setRested(left <= 0);
      if (left > 0) timer = window.setTimeout(rest, left);
    };
    const down = (e: Event) => { if (!(e instanceof KeyboardEvent && e.repeat)) moved.press = { times: moved.times }; };
    /* The click comes right after the finger went up; a click without a press (a screen reader) has none to look at. */
    const up = () => { const { press } = moved; window.setTimeout(() => { if (moved.press === press) moved.press = null; }, 400); };
    moved.cards.add(rest);
    if (pinned || !moved.pinned.has(id)) move(moved);
    if (pinned) moved.pinned.add(id);
    rest();
    for (const type of ["pointerdown", "keydown"]) window.addEventListener(type, down, true);
    for (const type of ["pointerup", "pointercancel", "keyup"]) window.addEventListener(type, up, true);
    return () => {
      for (const type of ["pointerdown", "keydown"]) window.removeEventListener(type, down, true);
      for (const type of ["pointerup", "pointercancel", "keyup"]) window.removeEventListener(type, up, true);
      window.clearTimeout(timer);
      moved.cards.delete(rest);
      if (pinned) moved.pinned.delete(id);
      /* A card in the conversation that only moves there, while its request still stands above the message field, makes no room for another. */
      if (pinned || !moved.pinned.has(id)) move(moved);
    };
  }, [moved, id, pinned]);
  return { rested, /** the press of this click began on what stands here now */ begunHere: () => !moved.press || moved.press.times === moved.times, moved };
}

export function useReadToEnd(id: string, says: string, facts: Rows, pinned: boolean) {
  const card = useRef<HTMLDivElement>(null), end = useRef<HTMLSpanElement>(null), actions = useRef<HTMLDivElement>(null);
  const seen = useRef({ to: 0, end: 0 }), keep = useRef<number | null>(null);
  const [state, setState] = useState({ says, open: [] as string[] });
  const [readSays, setReadSays] = useState<string | null>(null);
  const [waited, setWaited] = useState(false);
  const [loose, setLoose] = useState(false);
  const [off, setOff] = useState(false);
  const [ended, setEnded] = useState(false);
  /* Lines count once they are drawn: this looks at the next frame, when the card still stands where it was drawn. `after` hears what came of it. */
  const check = useRef<(person?: boolean) => void>(() => {}), after = useRef<((all: boolean | null) => void) | null>(null);
  const { rested, begunHere, moved } = useRest(id, pinned);
  const open = state.says === says ? state.open : [];
  const cut = facts.filter((f) => f.full && !open.includes(f.name)).map((f) => f.name);
  const whole = cut.length === 0;
  const read = readSays === says;

  /** Adds what is in view now to what was seen. True: all of it, and nothing is cut short. */
  const measure = (): boolean | null => {
    const tooLarge = runsOff(card.current);
    setOff(tooLarge);
    setEnded(false);
    if (tooLarge) return false;
    const view = look(card.current, end.current, actions.current);
    if (!view) return null;
    const so = seen.current;
    /* Lines moved (another width, larger letters): what was seen lies elsewhere now. */
    if (Math.abs(so.end - view.end) > SLACK) Object.assign(so, { to: 0, end: view.end });
    if (view.from <= so.to + SLACK && view.to > so.to && card.current) {
      const { top } = card.current.getBoundingClientRect();
      so.to = freeTo(card.current, top + so.to, top + view.to) - top;
    }
    const all = so.to >= view.end - SLACK;
    setEnded(all);
    return whole && all;
  };

  /* Before the measuring below: a new card, or another text, is read from its first line. */
  const last = useRef<string | null>(null);
  useLayoutEffect(() => {
    if (last.current !== null && last.current !== says) { move(moved); setReadSays(null); }
    last.current = says;
    seen.current = { to: 0, end: 0 };
    const box = pinned && card.current ? scroller(card.current) : null;
    if (box) box.scrollTop = 0;
  }, [says, pinned, moved]);

  const openKey = JSON.stringify(open);
  useLayoutEffect(() => {
    const place = () => setLoose(covers(card.current, actions.current));
    place();
    if (read) return;
    const sizes = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(() => { place(); onSize(); });
    let on = true, busy = false, byPerson = false;
    const whereIs = () => card.current?.getBoundingClientRect().top;
    const soon = (person = false) => {
      byPerson ||= person;
      if (busy) return;
      busy = true;
      requestAnimationFrame(() => {
        const drawnAt = whereIs();
        window.setTimeout(() => {
          busy = false;
          if (!on) return;
          if (!Object.is(whereIs(), drawnAt)) return soon();
          const all = measure(), then = after.current;
          if (all === true || (all === null && whole && byPerson)) setReadSays(says);
          else setWaited(true);
          byPerson = false;
          after.current = null;
          then?.(all);
        });
      });
    };
    check.current = soon;
    after.current = null;
    const onSize = () => soon();
    const onScroll = (e: Event) => {
      if (e.target instanceof Node && card.current && e.target.contains(card.current)) soon(true);
    };
    if (keep.current !== null) seen.current = { to: keep.current, end: look(card.current, end.current, actions.current)?.end ?? 0 };
    keep.current = null;
    soon();
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    window.addEventListener("resize", onSize);
    /* Moving about while enlarged scrolls no page. */
    const { visualViewport: screen } = window;
    for (const type of ["scroll", "resize"]) screen?.addEventListener(type, onSize);
    const box = card.current && scroller(card.current);
    for (const el of [card.current, actions.current, box]) if (el) sizes?.observe(el);
    return () => {
      on = false;
      document.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("resize", onSize);
      for (const type of ["scroll", "resize"]) screen?.removeEventListener(type, onSize);
      sizes?.disconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `measure` reads the refs and `whole`, which follows from `says` and `openKey`
  }, [says, read, openKey]);

  /** Opening or closing a text moves only the lines from there on: what was seen above it stays seen. */
  const setOpen = (names: string[], changed: string[]) => {
    const top = card.current?.getBoundingClientRect().top ?? 0, height = end.current?.getBoundingClientRect().bottom ?? 0;
    const rows = [...(card.current?.querySelectorAll<HTMLElement>("[data-fact]") ?? [])].filter((row) => changed.includes(row.dataset.fact ?? ""));
    const from = Math.min(...rows.map((row) => row.getBoundingClientRect().top - top));
    keep.current = Number.isFinite(from) && Number.isFinite(height) ? Math.min(seen.current.to, Math.max(0, from)) : 0;
    setState({ says, open: names });
  };
  /** The click on the sentence: first open what was cut short, then to the first line that was not seen yet, one screen at a time. It never confirms. */
  const further = () => {
    if (!whole) return setOpen([...open, ...cut], cut);
    if (after.current) return; /* the lines of the click before are not on the screen yet */
    after.current = (all) => {
      if (all !== false || !card.current) return;
      const box = scroller(card.current), { top, bottom } = freePlace(card.current);
      const by = card.current.getBoundingClientRect().top + seen.current.to - top - Math.min(24, (bottom - top) / 4);
      if (box) box.scrollTop += by;
      else window.scrollBy(0, by);
      after.current = () => {};
      check.current();
    };
    check.current(true);
  };
  const toggle = (name: string) => setOpen(open.includes(name) ? open.filter((n) => n !== name) : [...open, name], [name]);
  return { card, end, actions, read, ready: read && rested, begunHere, loose, /** it was not read at once: the sentence has its place, and keeps it */ waited, /** enlarged so far that its lines run off the screen */ off, /** every line was in view, but a text is still cut short */ onlyCut: ended && !whole, isOpen: (name: string) => open.includes(name), toggle, further };
}
