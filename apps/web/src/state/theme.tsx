/* Theme: system | light | dark on <html data-theme>. The user's stored choice (PATCH /api/auth/me) wins, then the
   server default (themeDefault), then this browser's last choice (avoids a flash before /me answers). */
import { createContext, useCallback, useContext, useLayoutEffect, useMemo, useState, type ReactNode } from "react";
import { usePatchMe } from "../api/auth";
import type { Theme } from "../api/types";
import { useSession } from "./session";

const STORAGE_KEY = "crewhub-theme";
export const THEMES: readonly Theme[] = ["system", "light", "dark"];

function isTheme(v: unknown): v is Theme {
  return v === "system" || v === "light" || v === "dark";
}
function readLocal(): Theme | null {
  try {
    const v = localStorage.getItem(STORAGE_KEY);
    return isTheme(v) ? v : null;
  } catch {
    return null;
  }
}
function writeLocal(theme: Theme) {
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    /* private mode: the server copy is the source of truth */
  }
}

interface ThemeState {
  theme: Theme;
  setTheme: (theme: Theme) => void;
  cycle: () => void;
}
const ThemeContext = createContext<ThemeState | null>(null);

export function ThemeProvider({ children }: { children: ReactNode }) {
  const { principal } = useSession();
  const { mutate: patchMe } = usePatchMe();
  const [local] = useState<Theme | null>(readLocal);
  /* The choice just made, shown at once while the PATCH is in flight; dropped when the server answers. */
  const [pending, setPending] = useState<Theme | null>(null);
  const server = principal?.theme ?? principal?.themeDefault ?? null;
  const theme: Theme = pending ?? server ?? local ?? "system";

  useLayoutEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
    if (server) writeLocal(server);
  }, [theme, server]);

  const setTheme = useCallback(
    (next: Theme) => {
      writeLocal(next);
      setPending(next);
      if (principal) patchMe({ theme: next }, { onSettled: () => setPending(null) });
    },
    [principal, patchMe],
  );
  const cycle = useCallback(() => setTheme(THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length]), [setTheme, theme]);
  const value = useMemo(() => ({ theme, setTheme, cycle }), [theme, setTheme, cycle]);
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeState {
  const s = useContext(ThemeContext);
  if (!s) throw new Error("useTheme outside ThemeProvider");
  return s;
}
