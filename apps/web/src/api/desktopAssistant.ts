/* CL-350 S2 (CL-399): 'Start my assistant' in the desktop app. The routes of services/api/.../desktop_assistant.py (CL-398) and the trust-terminal route (CL-400), hand-mirrored (JSON
   camelCase). The server answers FIXED WORDS only: a step is one of five words, an answer one of twenty; the page has one sentence per word. Owner only; a server answers 404 `not_desktop`. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError, api, faultOf, nameKeyLikeRefusal, shouldRetry } from "./client";
import { claudeKeys } from "./keys";
import type { DesktopAssistantOut as AssistantOut } from "./types";

export const STEP_WORDS = ["doctor", "herdr_session", "assistant", "postman", "other"] as const;
export type StepWord = (typeof STEP_WORDS)[number];
export const ANSWER_WORDS = [
  "ok", "already_running", "restarted", "old_python", "no_herdr", "no_session", "no_program", "not_logged_in", "no_api", "no_key", "no_lead", "no_postman", "no_skill",
  "lane_exists", "folder_untrusted", "name_taken", "pane_busy", "not_your_team", "start_unproven", "stale", "timeout", "unknown",
] as const;
export type AnswerWord = (typeof ANSWER_WORDS)[number];
export type RunState = "idle" | "running" | "finished" | "unknown";

export interface AssistantPlan { name: string; session: string; folder: string; digest: string }
export interface AssistantRun { state: RunState; answer: AnswerWord | null; steps: { step: StepWord; answer: AnswerWord }[]; startedAt: number | null }
/** AssistantOut here is the generated `DesktopAssistantOut` (CL-610.2; contracts/desktop.py has a second AssistantOut). `trustTerminal` false (a service install on Linux/WSL, CL-536): there is no trust-terminal route; the page shows the folder-trust step as a command to copy. */
export type { DesktopAssistantOut as AssistantOut } from "./types";
export interface AssistantSetupBody { kind: string; model: string; effort: string; planDigest: string }

/** What a refused start says: one of the form's own words (`stale`, `running`, `no_lead`, else `failed`), or, for `effort_not_offered` (a code whose sentence is the server's own,
   `USES_SERVER_SENTENCE`), the server's sentence itself, which names the model's efforts (CL-676). */
export type StartRefusal = { word: string } | { sentence: string };
export function startRefusal(e: unknown): StartRefusal {
  if (e instanceof ApiError && e.code === "effort_not_offered" && e.message) return { sentence: e.message };
  const named = nameKeyLikeRefusal(e); // CL-681: the desktop lead's name looks like a key: the server's sentence
  if (named) return { sentence: named };
  return { word: e instanceof ApiError && ["stale", "running", "no_lead"].includes(e.code) ? e.code : faultOf(e) ?? "failed" };
}
/** What the card says: the server's sentence, what is known after a fault, or the card's own words for this refusal. */
export function refusalText(refused: StartRefusal, words: string, t: (key: string) => string): string {
  if ("sentence" in refused) return refused.sentence;
  return t(refused.word.startsWith("fault_") ? `error.${refused.word}` : `${words}.${refused.word}`);
}

export const assistantKey = ["desktop-assistant"] as const;
const POLL_MS = 2000;

/** The plan and the last run. While a run goes on it asks again every 2 s (the server's lock decides `running`). */
export function useDesktopAssistant(enabled: boolean) {
  return useQuery({
    queryKey: assistantKey, enabled, retry: shouldRetry, queryFn: () => api.get<AssistantOut>("/api/desktop/assistant"),
    refetchInterval: (q) => (q.state.data?.run.state === "running" ? POLL_MS : false),
  });
}

export function useStartAssistant() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (body: AssistantSetupBody) => api.post<AssistantOut>("/api/desktop/assistant/setup", body), onSettled: () => void qc.invalidateQueries({ queryKey: assistantKey }) });
}

/** CL-400: the card of the trust step: which agent, which program, and the digest a click must carry (the folder is never sent; the card's `line` is shown to be copied, Terminal opens as a plain window). Refused (409) when nothing says the folder is untrusted. */
export interface TrustCard { v: 1; agent: string; program: "claude" | "codex"; digest: string; /** ONE copyable line: cd '<folder>' && <program> */ line: string }
export function useTrustCard(agent: string, enabled: boolean) {
  return useQuery({ queryKey: claudeKeys.trustCard(agent), enabled, retry: false, queryFn: () => api.get<TrustCard>(`/api/desktop/trust-terminal?agent=${encodeURIComponent(agent)}`) });
}

/** CL-400/CL-401: opens Terminal with the digest of the card that was shown (a changed lane = 409 stale). `mode` says what the person finds there: "running" = the program is ALREADY started in the folder (nothing to paste: pasting would type into the running program), "plain" = an empty window, the card's line is to be pasted. The person answers the program's own trust question there. */
export function useOpenTrustTerminal() {
  return useMutation({ mutationFn: (body: { agent: string; digest: string }) => api.post<{ v: 1; opened: true; program: "claude" | "codex"; mode: "running" | "plain" }>("/api/desktop/trust-terminal", body) });
}

/** Is there a trust-terminal route here (the Mac app, a Mac service)? Unknown until the assistant answered: true, as before. */
export const hasTrustRoute = (data: AssistantOut | undefined) => data?.trustTerminal !== false;

/** Does this run say a folder is untrusted: the one answer that has a button. */
export const needsTrust = (run: AssistantRun) => run.answer === "folder_untrusted" || run.steps.some((s) => s.answer === "folder_untrusted");
