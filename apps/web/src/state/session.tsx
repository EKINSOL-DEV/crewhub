/* Session: who is signed in, from GET /api/auth/me. `anon` = 401 (or the session-lost handler set me = null),
   `loading` = first answer pending, `error` = /me failed for another reason (5xx, network): not the same as signed out. */
import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import { ApiError, signedOutNotSaved } from "../api/client";
import { useLogin, useLogout, useMe } from "../api/auth";
import type { PrincipalOut } from "../api/types";

export type SessionStatus = "loading" | "authed" | "anon" | "error";

interface Session {
  status: SessionStatus;
  principal: PrincipalOut | null;
  isAdmin: boolean;
  /** The owner-only switches: false unless the server said `isOwner` (fail closed; the server enforces it anyway). */
  isOwner: boolean;
  /** True when /api/auth/me advertises local jobs (desktop app or installed service). */
  isDesktop: boolean;
  /** Set when /me failed for a reason other than 401 (server down). */
  error: ApiError | null;
  retry: () => void;
  login: (id: string, password: string) => Promise<void>;
  /** Rejects when this browser is still signed in. */
  logout: () => Promise<void>;
  /** Signed out here, but the server could not save it: the sign-in page says so. */
  signOutNotSaved: boolean;
}

const SessionContext = createContext<Session | null>(null);

export function SessionProvider({ children }: { children: ReactNode }) {
  const me = useMe();
  const { refetch } = me;
  const { mutateAsync: loginAsync } = useLogin();
  const { mutateAsync: logoutAsync } = useLogout();
  const [signOutNotSaved, setNotSaved] = useState(false);
  const value = useMemo<Session>(() => {
    const unauth = me.error instanceof ApiError && me.error.status === 401;
    /* react-query keeps the last data after a failed refetch; a 401 must still sign the user out. */
    const principal = unauth ? null : (me.data?.principal ?? null);
    const failure = me.error instanceof ApiError && !unauth ? me.error : null;
    const status: SessionStatus = principal ? "authed" : failure ? "error" : me.isPending ? "loading" : "anon";
    return {
      status,
      principal,
      isAdmin: principal?.kind === "user" && principal.role === "admin",
      isOwner: principal?.kind === "user" && principal.isOwner === true,
      isDesktop: principal !== null && me.data?.desktop === true,
      error: failure,
      retry: () => void refetch(),
      login: async (id, password) => {
        await loginAsync({ id, password });
        setNotSaved(false);
      },
      logout: async () => {
        try {
          await logoutAsync();
          setNotSaved(false);
        } catch (error) {
          if (!signedOutNotSaved(error)) throw error;
          setNotSaved(true);
        }
      },
      signOutNotSaved,
    };
  }, [me.data, me.error, me.isPending, refetch, loginAsync, logoutAsync, signOutNotSaved]);
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): Session {
  const s = useContext(SessionContext);
  if (!s) throw new Error("useSession outside SessionProvider");
  return s;
}
