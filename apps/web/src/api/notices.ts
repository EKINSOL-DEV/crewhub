/* The four small notice routes every signed-in page polls: the hourly ticket check (the consistency router), the postman's state, the expired logins (the needs-login router) and what waits too long. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { noticeKeys } from "./keys";
import type { LateResponse, PostmanOut } from "./types";

/** CL-393: the last hourly ticket check (CL-344): `at` is null before the first run; each finding names a ticket and says in one sentence what differs. */
export interface ConsistencyReport {
  at: string | null;
  count: number;
  line: string;
  findings: { ticket: string; key: string; project: string; code: string; text: string }[];
}
export function useConsistency(enabled = true) {
  return useQuery({
    queryKey: noticeKeys.consistency,
    queryFn: () => api.get<ConsistencyReport>("/api/consistency"),
    enabled,
    refetchInterval: 60_000,
    retry: false,
  });
}

/** CL-416: the postman's state, one word, for every signed-in person. Polled every 30 s and asked again on `team.updated`. */
export function usePostman(enabled = true) {
  return useQuery({
    queryKey: noticeKeys.postman,
    queryFn: () => api.get<PostmanOut>("/api/postman"),
    enabled,
    refetchInterval: 30_000,
    retry: false,
  });
}

/** CL-329: the agents whose tool says the login expired (name, since) and the ones that came back in the last ten minutes. Polled every 30 s:
    nothing here is a secret, only names and times. */
export interface NeedsLoginNotice {
  needsLogin: { agent: string; since: string }[];
  back: { agent: string; at: string; held: number }[];
}
export function useNeedsLogin(enabled = true) {
  return useQuery({
    queryKey: noticeKeys.needsLogin,
    queryFn: () => api.get<NeedsLoginNotice>("/api/needs-login"),
    enabled,
    refetchInterval: 30_000,
    retry: false,
  });
}

/** CL-928: per agent, what is due for longer than 30 minutes, since when and why. The server knows it without the watcher. Polled every 30 s. */
export function useLateDeliveries(enabled = true) {
  return useQuery({
    queryKey: noticeKeys.late,
    queryFn: () => api.get<LateResponse>("/api/deliveries/late"),
    enabled,
    refetchInterval: 30_000,
    retry: false,
  });
}
