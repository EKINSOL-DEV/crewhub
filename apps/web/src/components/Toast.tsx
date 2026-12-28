/* Toasts (kit .toast): useToast().toast(title, body?, action?). It goes away by itself after the time its text needs: 6 s for a
   short one, at most 20 s. Each has a clock of its own, also with several at once; it stands still while the pointer or the
   focus is on that toast, and then begins again; errors use toastError(err). `action` is a navigation link (Button `link`, `to`) that also closes
   the toast, e.g. "View archive". A toast with an action never auto-dismisses: the region comes after the whole app in
   the tab order, so a keyboard user needs more time to reach it; it closes by the action or the dismiss button.
   The region sits above the router (AppProviders), so the action is an anchor (`href`) that navigates client-side
   through state/nav's goTo on a plain click; a modified or middle click keeps the browser's own behaviour. */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { accessStays, ApiError, nameKeyLikeRefusal, noClaimingHostRefusal, setNotInHistoryHandler } from "../api/client";
import { refusedDone } from "./ticket/subtasks";
import { goTo } from "../state/nav";
import { useT } from "../i18n";
import { Icon } from "./Icon";
import { Button } from "./primitives";

export interface ToastAction {
  /** Already translated. */
  label: string;
  to: string;
}
interface ToastItem {
  id: number;
  title: string;
  body?: string;
  action?: ToastAction;
}
interface ToastApi {
  toast: (title: string, body?: string, action?: ToastAction) => void;
  toastError: (err: unknown) => void;
}
const ToastContext = createContext<ToastApi | null>(null);
const SHORTEST_MS = 6000;
const LONGEST_MS = 20_000;
/** Two seconds to see it, and then the time to read it slowly: some 14 characters a second. */
const lifetime = ({ title, body = "" }: { title: string; body?: string }) => Math.min(LONGEST_MS, Math.max(SHORTEST_MS, 2000 + 70 * (title.length + body.length)));
const MAX_REFUSED_SHOWN = 3;

export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useT();
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextId = useRef(1);
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());
  const dismiss = useCallback((id: number) => {
    clearTimeout(timers.current.get(id));
    timers.current.delete(id);
    setItems((cur) => cur.filter((i) => i.id !== id));
  }, []);
  const hold = useCallback((id: number) => clearTimeout(timers.current.get(id)), []);
  const start = useCallback((id: number, ms: number) => timers.current.set(id, setTimeout(() => dismiss(id), ms)), [dismiss]);
  /* Restarts the timer after a hold; a toast without one (it has an action) stays. */
  const release = useCallback(
    (id: number, ms: number) => {
      if (!timers.current.has(id)) return;
      clearTimeout(timers.current.get(id));
      start(id, ms);
    },
    [start],
  );
  const toast = useCallback(
    (title: string, body?: string, action?: ToastAction) => {
      const id = nextId.current++;
      setItems((cur) => [...cur, { id, title, body, action }]);
      if (!action) start(id, lifetime({ title, body }));
    },
    [start],
  );
  useEffect(() => {
    setNotInHistoryHandler(() => toast(t("common.notInHistory")));
    return () => setNotInHistoryHandler(null);
  }, [t, toast]);
  const toastError = useCallback(
    (err: unknown) => {
      /* A parent cannot be Done while a subtask is open (CL-111): say which ones, and go to them. */
      const refused = refusedDone(err);
      if (refused) {
        const shown = refused.open.slice(0, MAX_REFUSED_SHOWN).map((o) => {
          const facts = [o.status ? t(`status.${o.status}`) : null, o.assigneeId].filter(Boolean).join(", ");
          return `${o.title ? `${o.key} ${o.title}` : o.key}${facts ? ` (${facts})` : ""}`;
        });
        const more = refused.open.length - shown.length;
        const list = [...shown, ...(more > 0 ? [t("subtasks.refused.more", { n: more })] : [])].join(", ");
        toast(
          t("subtasks.refused.title", { key: refused.parentKey ?? "" }).trim(),
          refused.open.length === 1 ? t("subtasks.refused.one", { list }) : t("subtasks.refused.other", { n: refused.open.length, list }),
          refused.parentKey ? { label: t("subtasks.refused.show"), to: `/t/${refused.parentKey}#subtasks` } : undefined,
        );
        return;
      }
      const named = nameKeyLikeRefusal(err) ?? noClaimingHostRefusal(err) ?? accessStays(err); // CL-681: a new name that looks like a key; CL-731: a lead start no computer can claim: the server's sentence
      if (named) return void toast(t("common.error"), named);
      const code = err instanceof ApiError ? err.code : null;
      const key = code && code !== "network" ? `error.${code}` : null;
      const known = key ? t(key) : null;
      toast(t("common.error"), known && known !== key ? known : err instanceof Error ? err.message : undefined);
    },
    [t, toast],
  );
  const api = useMemo(() => ({ toast, toastError }), [toast, toastError]);
  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="toast-region" role="status" aria-live="polite">
        {items.map((i) => (
          <div
            className="toast"
            key={i.id}
            onMouseEnter={() => hold(i.id)}
            onMouseLeave={(e) => !e.currentTarget.contains(document.activeElement) && release(i.id, lifetime(i))}
            onFocus={() => hold(i.id)}
            onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && !e.currentTarget.matches(":hover") && release(i.id, lifetime(i))}
          >
            <span className="toast-mark" aria-hidden="true" />
            <div className="toast-body">
              <div className="toast-title">{i.title}</div>
              {i.body ? <div className="toast-text">{i.body}</div> : null}
              {i.action ? (
                <Button
                  variant="link"
                  size="sm"
                  className="toast-action"
                  href={i.action.to}
                  onClick={(e) => {
                    const to = i.action!.to;
                    dismiss(i.id);
                    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
                    e.preventDefault();
                    goTo(to);
                  }}
                >
                  {i.action.label}
                </Button>
              ) : null}
            </div>
            <Button variant="ghost" size="sm" iconOnly icon={<Icon name="x" size="sm" />} aria-label={t("common.dismiss")} onClick={() => dismiss(i.id)} />
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const s = useContext(ToastContext);
  if (!s) throw new Error("useToast outside ToastProvider");
  return s;
}
