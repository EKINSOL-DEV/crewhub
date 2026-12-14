/* The team api module: GET /api/team. Invalidated by `team.updated` (state/events.tsx); it also polls, because the probe rewrites the
   snapshot's timestamp every 30 s without an event and the stream may be down. */
import { useQuery } from "@tanstack/react-query";
import { api } from "./client";
import { miscKeys } from "./keys";
import { useAuthed } from "./session";
import type { TeamSnapshot } from "./types";

export const TEAM_POLL_MS = 30_000;

export const useTeam = () =>
  useQuery({ queryKey: miscKeys.team, queryFn: () => api.get<TeamSnapshot>("/api/team"), enabled: useAuthed(), refetchInterval: TEAM_POLL_MS });
