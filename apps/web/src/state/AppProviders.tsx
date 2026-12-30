/* Provider stack: query client, language, session, theme, toasts, icon sprite and the styles. main.tsx wraps the
   router in it. T8 later adds its events provider here. `client` lets tests inject a QueryClient. */
import { MutationCache, QueryCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { isSessionLost, retryDelay, sessionLost, setSessionLostHandler, shouldRetry } from "../api/client";
import { keys } from "../api/keys";
import { IconSprite } from "../components/Icon";
import { ToastProvider } from "../components/Toast";
import { DirectoryProvider, type IntakeTransport } from "../intake/Directory";
import { LangContext } from "../i18n";
import "../styles/tokens.css";
import "../styles/kit.css";
import "../styles/shell.css";
import { EventsProvider } from "./events";
import { SessionProvider } from "./session";
import { ThemeProvider } from "./theme";

/* A 401 from any call while signed in means the session is gone. Mark the session signed out (`me = null`) without
   asking /me again: no refetch loop, the shell redirects to /login. The other cached answers are not removed here:
   removing a query under a still-mounted observer makes that observer recreate and refetch it in the render before
   the shell leaves (the whole dashboard fetched twice, ~1 in 60 loads). They are unreachable while signed out and
   useLogin clears the cache, so the next user never sees them. */
function dropSession(client: QueryClient) {
  client.setQueryData(keys.me, null);
}

function makeClient() {
  const client: QueryClient = new QueryClient({
    defaultOptions: { queries: { staleTime: 5_000, retry: shouldRetry, retryDelay } },
    /* /me's own 401 is the normal signed-out answer; the session hook handles it. */
    queryCache: new QueryCache({ onError: (e, q) => q.queryKey[0] !== keys.me[0] && isSessionLost(e) && sessionLost() }),
    mutationCache: new MutationCache({ onError: (e) => isSessionLost(e) && sessionLost() }),
  });
  return client;
}

export function AppProviders({ children, client, intake }: { children: ReactNode; client?: QueryClient; intake?: IntakeTransport }) {
  const [queryClient] = useState(() => client ?? makeClient());
  useEffect(() => {
    setSessionLostHandler(() => dropSession(queryClient));
    return () => setSessionLostHandler(null);
  }, [queryClient]);
  return (
    <QueryClientProvider client={queryClient}>
      <LangContext.Provider value="en">
        <SessionProvider>
          <ThemeProvider>
            <ToastProvider>
              <IconSprite />
              <EventsProvider>
                {intake ? <DirectoryProvider send={intake}>{children}</DirectoryProvider> : children}
              </EventsProvider>
            </ToastProvider>
          </ThemeProvider>
        </SessionProvider>
      </LangContext.Provider>
    </QueryClientProvider>
  );
}

export default AppProviders;
