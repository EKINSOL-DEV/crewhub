/* The first-start setup bodies (CL-43 O2a, services/api/.../api/routers/setup.py). They are not in types.ts: that file mirrors the
   contract models key by key (test_contracts), and the setup router keeps its two bodies next to itself. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { api } from "./client";
import { keys, setupKeys } from "./keys";
import type { LoginResponse, MeResponse } from "./types";

export interface SetupStatusResponse {
  needsSetup: boolean;
  /** CL-303: false only while a fresh installation waits for its first lead to be named (the owner does it in the lead step). */
  leadChosen?: boolean;
  /** CL-962: the day (`YYYY-MM-DD`, UTC) of the newest copy of a database from before this one. Only while there is no account. */
  earlierCopy?: string | null;
}

export interface SetupLeadRequest {
  name: string;
  session: string;
}

export interface SetupLeadResponse {
  leadChosen: boolean;
  name: string;
  session: string;
}

export interface SetupAdminRequest {
  token: string;
  id: string;
  name: string;
  password: string;
}

/** First-start setup (public): is the first admin still to be made? Never retried on its own, never kept (the answer changes once). */
export function useSetupStatus() {
  return useQuery({
    queryKey: setupKeys.status,
    queryFn: () => api.get<SetupStatusResponse>("/api/setup/status"),
    retry: false,
    staleTime: 0,
  });
}

/** The first admin: the answer opens the session, exactly like a login. A plain request, not a react-query mutation: the token and
    the password must not sit in the MutationCache (its `variables`) after the request, and a refused token is no "session lost". */
export function useSetupAdmin() {
  const qc = useQueryClient();
  const [pending, setPending] = useState(false);
  const run = useCallback(
    async (body: SetupAdminRequest) => {
      setPending(true);
      try {
        const { user } = await api.post<LoginResponse>("/api/setup/admin", body);
        /* No `qc.clear()` as the login does: nobody was signed in, there is nothing of another user to drop. */
        qc.setQueryData<MeResponse>(keys.me, { principal: user });
        void qc.invalidateQueries({ queryKey: keys.me });
        qc.setQueryData<SetupStatusResponse>(setupKeys.status, { needsSetup: false });
      } finally {
        setPending(false);
      }
    },
    [qc],
  );
  return { run, pending };
}

/** CL-303: the owner names the first lead and chooses its session; the lead, the Inbox and the placement of the other agents appear, so everything is read again. */
export function useSetupLead() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SetupLeadRequest) => api.post<SetupLeadResponse>("/api/setup/lead", body),
    onSuccess: () => {
      qc.setQueryData<SetupStatusResponse>(setupKeys.status, { needsSetup: false, leadChosen: true });
      void qc.invalidateQueries();
    },
  });
}
