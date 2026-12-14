/* The desktop router's api module: the Claude Code install, the background jobs, the crewhub command and the sharing name. The desktop lead and assistant have their own modules (desktopLead.ts, desktopAssistant.ts). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, shouldRetry } from "./client";
import type { CommandResponse, JobsResponse, SharingResponse } from "./desktopTypes";
import { keys, claudeKeys } from "./keys";

/** CL-248 Q2: "Install Claude Code" in the desktop app (the owner). The offer (or why there is none) and the last run in fixed words; polled only while a run goes. */
export interface ClaudeInstallState {
  v: 1;
  offer: { platform: string; fingerprint: string; digest: string } | null;
  why: "unsupported" | "present" | "not_ready" | null;
  run: { state: "idle" | "running" | "finished" | "unknown"; answer: string | null; startedAt: number | null };
}
export const CLAUDE_INSTALL_POLL_MS = 2_000;
export function useClaudeInstall(enabled = true) {
  return useQuery({
    queryKey: claudeKeys.install, queryFn: () => api.get<ClaudeInstallState>("/api/desktop/claude-install"), enabled, retry: shouldRetry,
    refetchInterval: (q) => (q.state.data?.run.state === "running" ? CLAUDE_INSTALL_POLL_MS : false),
  });
}
export function useStartClaudeInstall() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (digest: string) => api.post<ClaudeInstallState>("/api/desktop/claude-install", { digest }),
    onSuccess: (done) => qc.setQueryData<ClaudeInstallState>(claudeKeys.install, done),
    onSettled: () => { void qc.invalidateQueries({ queryKey: claudeKeys.install }); },
  });
}

/** CL-248 Q2: the owner's "Try again" after the vendor's installer timed out: wipes that status on the server (the card then asks again). */
export function useRetryClaudeInstall() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<ClaudeInstallState>("/api/desktop/claude-install/retry"),
    onSuccess: (done) => qc.setQueryData<ClaudeInstallState>(claudeKeys.install, done),
    onSettled: () => { void qc.invalidateQueries({ queryKey: claudeKeys.install }); },
  });
}

/** The desktop app's background jobs in fixed words (admin). Polled every 5 s: the supervisor rewrites its file on every change. */
export const JOBS_POLL_MS = 5_000;
export function useDesktopJobs(enabled = true) {
  return useQuery({ queryKey: keys.desktopJobs, queryFn: () => api.get<JobsResponse>("/api/desktop/jobs"), enabled, refetchInterval: (q) => (q.state.data?.file === "not_desktop" ? false : JOBS_POLL_MS), retry: shouldRetry });
}

/** CL-332: which `crewhub` command answers on this machine (the desktop app; an admin reads it). The owner's yes replaces a dead wrapper. */
export function useDesktopCommand(enabled = true) {
  return useQuery({ queryKey: keys.desktopCommand, queryFn: () => api.get<CommandResponse>("/api/desktop/command"), enabled, retry: shouldRetry });
}
export function useReplaceDesktopCommand() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (fingerprint: string) => api.post<CommandResponse>("/api/desktop/command/replace", { fingerprint }),
    onSuccess: (done) => qc.setQueryData<CommandResponse>(keys.desktopCommand, done),
  });
}

/** CL-347: the desktop app's Tailscale name (an admin reads it; only the owner changes it). */
export function useDesktopSharing(enabled = true) {
  return useQuery({ queryKey: keys.desktopSharing, queryFn: () => api.get<SharingResponse>("/api/desktop/sharing"), enabled, retry: shouldRetry });
}
export function useSetDesktopSharing() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (host: string | null) => api.put<SharingResponse>("/api/desktop/sharing", { host }),
    onSuccess: (done) => qc.setQueryData<SharingResponse>(keys.desktopSharing, done),
  });
}
