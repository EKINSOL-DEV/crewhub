/* The one keydown listener behind the keyboard shortcuts (CL-15). It filters what may become a shortcut (no fields, no
   open menu or dialog, no modifiers, no IME), feeds the matcher from `state/shortcuts.ts` and runs the action.
   Rendered once by the app shell; renders nothing. */
import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useHandlers } from "../../state/shortcutHandlers";
import { createMatcher, isOverlayTarget, isTypingTarget, SEQUENCE_MS, type ShortcutActions } from "../../state/shortcuts";
import { SequenceHint, type Hint } from "./SequenceHint";
import "./help.css";

interface Props {
  openHelp: () => void;
}

export function ShortcutHost({ openHelp }: Props) {
  const navigate = useNavigate();
  const location = useLocation();
  const handlers = useHandlers();
  const matcher = useRef(createMatcher());
  const [hint, setHint] = useState<Hint | null>(null);
  /* The actions read the latest route and callbacks without re-binding the listener on every render. */
  const live = useRef({ navigate, location, openHelp });
  useEffect(() => {
    live.current = { navigate, location, openHelp };
  });

  useEffect(() => {
    const actions: ShortcutActions = {
      go: (path) => void live.current.navigate(path),
      newTicket: () => {
        const project = /^\/p\/([^/]+)/.exec(live.current.location.pathname)?.[1];
        void live.current.navigate(project ? `/new?project=${project}` : "/new");
      },
      focusSearch: () => {
        const box = document.getElementById("q");
        if (!box || box.offsetParent === null) return void window.dispatchEvent(new Event("chl:open-search")); // a phone: the box opens first
        box.focus();
        if (box instanceof HTMLInputElement) box.select();
      },
      focusProjects: () => {
        document.querySelector<HTMLElement>("#sidebar .nav-row a.nav-item, #sidebar a, #sidebar button")?.focus();
      },
      openHelp: () => live.current.openHelp(),
      handle: (id) => handlers.get(id)?.(),
    };
    /* The hint lives exactly as long as the half-typed sequence: any end of it (a run, a wrong key, Escape, a field taking the
       keys, the time) takes the panel down. */
    let timer: number | undefined;
    const clear = () => {
      window.clearTimeout(timer);
      setHint(null);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.repeat) return; // a held key (auto-repeat) is neither a new press nor the end of a half-typed sequence
      if (isTypingTarget(e.target) || isOverlayTarget(e.target)) {
        matcher.current.reset();
        clear();
        return;
      }
      if (e.key === "Shift" || e.key === "CapsLock") return; // typing `?` needs Shift: the half-typed sequence (and its hint) stays
      const hit = matcher.current.press(e);
      if (hit.kind === "none") {
        clear();
        return;
      }
      e.preventDefault(); // `/` must not be typed into the search box it just focused
      if (hit.kind === "pending") {
        window.clearTimeout(timer);
        setHint({ prefix: [...matcher.current.prefix], options: matcher.current.next });
        timer = window.setTimeout(() => {
          matcher.current.reset();
          setHint(null);
        }, SEQUENCE_MS);
        return;
      }
      clear();
      hit.shortcut.run?.(actions);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      window.clearTimeout(timer);
    };
  }, [handlers]);
  return <SequenceHint hint={hint} />;
}
