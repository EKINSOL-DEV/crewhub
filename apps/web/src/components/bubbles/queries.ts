import { useCallback } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { agentSummaryPath, useDockAgents } from "../../api/agents";
import { deleteAttachment } from "../../api/attachments";
import { api, ApiError, shouldRetry } from "../../api/client";
import { chatCanOpen, dmKeys, dmThreadPath, liveLeadOf, useBubblesFeature } from "../../api/dm";
import { useSession } from "../../state/session";
import { MAX_UPLOAD_BYTES, postFile, uploadErrorCode } from "../richtext/paste";
import { canSend, MAX_CHAT_FILES, messageMarkdown, type StagedFile } from "./attachments";
import type { AgentSummaryResponse, DmMessageRequest, DmMessageResponse, DmMessagesResponse } from "../../api/types";

interface ChatDraft { text: string; files: StagedFile[]; submittedText: string | null; unanswered: string; clientId: string | null; pending: boolean; error: boolean; gated: boolean; reason: "key_like" | "attachment_foreign" | "rate_limited" | null; limit: { n: number; until: number } | null }
const emptyDraft = (): ChatDraft => ({ text: "", files: [], submittedText: null, unanswered: "", clientId: null, pending: false, error: false, gated: false, reason: null, limit: null });

/* CL-281 B: another page can open a chat with a line READY in its message field (never sent: the owner reads it and sends it). `prefillDraft` writes the draft of the chat
   (the same cache entry `useChat` reads); `openChat` says WHICH agent to open, by id only, in one window event the dock listens to. The dock opens only an agent that is in its
   own chat list, so the event can name nothing else. A draft that holds other text keeps it and gets the line on a new line after it; an earlier `Create the lead` line is replaced. */
export const OPEN_CHAT_EVENT = "crewhub:open-chat";
/* CL-958: `requestId` names a request card of that chat to bring into view. It only shows the card: it presses nothing, and an id the chat does not have does nothing. */
export const openChat = (agentId: string, requestId?: string) => window.dispatchEvent(new CustomEvent(OPEN_CHAT_EVENT, { detail: { agentId, requestId } }));
/* What the message box holds after the button: a box that is empty, or holds only an earlier `Create the lead ...` line (each of its lines), is REPLACED by the new line (CL-291:
   the old line used to stay, and what was sent was the old one); any other text is kept and the line goes under it. The card shows this very text. */
const EARLIER_LINE = /^Create the lead\b/;
export function draftWithLine(current: string, line: string): string {
  const lines = current.split("\n").map((l) => l.trim()).filter((l) => l !== "");
  return lines.every((l) => EARLIER_LINE.test(l)) ? line : `${current}\n${line}`;
}
export function prefillDraft(qc: QueryClient, person: string, agent: string, line: string) {
  qc.setQueryData<ChatDraft>(dmKeys.draft(person, agent), (current) => {
    const draft = current ?? emptyDraft();
    return { ...draft, text: draftWithLine(draft.text, line) };
  });
}
/* CL-686: "ask this agent in the Chat" (the assistant in the automation builder, a project's lead in Scheduled). The button exists only where the Chat can open that agent (`chatCanOpen`: an admin,
   the feature on, the agent an enabled lead of the dock's list); pressing it puts `line` in the agent's message box (not twice) and opens the chat. Nothing is sent. The caller keeps its own sentence and its own choice of agent.
   The function stays the same while person, agent and line do: a phone page puts it in its bar, and a new one at every draw would set the bar without end. */
export function useAskInChat(agentId: string | undefined, line: string): (() => void) | null {
  const qc = useQueryClient();
  const { isAdmin, principal } = useSession();
  const feature = useBubblesFeature(isAdmin);
  const agents = useDockAgents(isAdmin);
  const person = principal?.id;
  const ask = useCallback(() => {
    if (person === undefined || agentId === undefined) return;
    const key = dmKeys.draft(person, agentId);
    const held = qc.getQueryData<{ text: string }>(key)?.text ?? "";
    if (!held.includes(line.trim())) prefillDraft(qc, person, agentId, line);
    openChat(agentId);
  }, [qc, person, agentId, line]);
  return chatCanOpen(isAdmin, feature.data, liveLeadOf(agents.data?.agents, agentId)) && person !== undefined ? ask : null;
}
/** The text now in the message box of that chat (the same cache entry; it follows what is typed there). */
export function useDraftText(person: string, agent: string): string {
  return useQuery<ChatDraft | undefined>({ queryKey: dmKeys.draft(person, agent), enabled: false, queryFn: async () => undefined, gcTime: Infinity }).data?.text ?? "";
}

/* What the server refused, when the person can do something about it: a typed key (`key_like`) or a file that is gone, not theirs or already in a message (`attachment_foreign`). Anything else is the generic retry text. */
/** CL-232: the chat limit's refusal carries the limit and the seconds until a send fits again; the clock time is made HERE, in the reader's zone. */
function rateLimit(error: unknown): ChatDraft["limit"] {
  const detail = error instanceof ApiError ? (error.detail as { limit?: unknown; retryAfterSeconds?: unknown } | null) : null;
  return typeof detail?.limit === "number" && typeof detail.retryAfterSeconds === "number" ? { n: detail.limit, until: Date.now() + detail.retryAfterSeconds * 1000 } : null;
}

function sendReason(error: unknown): ChatDraft["reason"] {
  if (!(error instanceof ApiError)) return null;
  if (error.code === "attachment_foreign") return "attachment_foreign";
  if (error.code === "too_many_attempts" && rateLimit(error)) return "rate_limited";
  const detail = error.detail as { reason?: string } | null;
  return error.code === "validation_error" && detail?.reason === "key_like" ? "key_like" : null;
}

/** Whether the message of a failed send may have been stored all the same: the connection broke, or what came back is not the server's own refusal. */
const maybeStored = (error: unknown) => !(error instanceof ApiError) || error.status >= 500 || error.code === "network" || error.code === "internal_error";

export function useChat(agent: string, person: string) {
  const path = dmThreadPath(agent);
  const qc = useQueryClient();
  const messages = useInfiniteQuery({ queryKey: dmKeys.messages(agent), initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => api.get<DmMessagesResponse>(`${path}/messages${pageParam ? `?before=${encodeURIComponent(pageParam)}` : ""}`),
    getNextPageParam: (page) => page.nextCursor, retry: shouldRetry });
  const summary = useQuery({ queryKey: dmKeys.summary(agent), queryFn: () => api.get<AgentSummaryResponse>(agentSummaryPath(agent)), retry: shouldRetry });
  // Query cache is cleared on login/logout; unresolved drafts are scoped to this person and thread.
  const draftKey = dmKeys.draft(person, agent);
  const draft = useQuery<ChatDraft>({ queryKey: draftKey, enabled: false, queryFn: emptyDraft, initialData: emptyDraft, gcTime: Infinity });
  const updateDraft = (patch: Partial<ChatDraft>) => qc.setQueryData<ChatDraft>(draftKey, (current) => ({ ...(current ?? emptyDraft()), ...patch }));
  const send = useMutation({ mutationFn: (body: DmMessageRequest) => api.post<DmMessageResponse>(`${path}/messages`, body),
    onError: (error, body) => updateDraft({ ...(maybeStored(error) && { unanswered: `${qc.getQueryData<ChatDraft>(draftKey)?.unanswered ?? ""}\n${body.bodyMarkdown}` }), pending: false, error: true, gated: error instanceof ApiError && error.code === "dispatch_gated", reason: sendReason(error), limit: rateLimit(error) }),
    onSuccess: async () => {
      qc.setQueryData(draftKey, emptyDraft());
      await qc.invalidateQueries({ queryKey: dmKeys.messages(agent) });
      await qc.invalidateQueries({ queryKey: dmKeys.threads });
    } });
  const submit = () => {
    const current = qc.getQueryData<ChatDraft>(draftKey) ?? emptyDraft();
    if (current.pending || !canSend(current.text, current.files)) return;
    const markdown = messageMarkdown(current.text, current.files);
    const clientId = current.submittedText === markdown && current.clientId ? current.clientId : crypto.randomUUID();
    updateDraft({ clientId, submittedText: markdown, pending: true, error: false, gated: false, reason: null, limit: null });
    send.mutate({ bodyMarkdown: markdown, clientId });
  };
  /* Pasted, dropped or picked files: a chip each (uploading, then ready or failed). The draft keeps the chips, so a closed and reopened chat or a thread switch keeps
     them; a refused file never makes a request. A file whose chip is removed is deleted on the server at once, also when it was still going up (CL-931: else it stays there for a month).
     Not when it is in the message being sent now, or in one whose answer was lost (`unanswered`, until a send succeeds): that one may have arrived, and deleting would take
     the file out of it. A refusal of a later try says nothing about the first. */
  const patchFile = (id: string, patch: Partial<StagedFile>) => qc.setQueryData<ChatDraft>(draftKey, (c) => ({ ...(c ?? emptyDraft()), files: (c ?? emptyDraft()).files.map((f) => (f.id === id ? { ...f, ...patch } : f)) }));
  const discard = (attachmentId: string) => void deleteAttachment(attachmentId).catch(() => undefined);
  const stage = (file: File) => {
    const id = crypto.randomUUID();
    const base = { id, name: file.name || "image.png", size: file.size, mime: file.type };
    const count = (qc.getQueryData<ChatDraft>(draftKey) ?? emptyDraft()).files.length;
    const refused = count >= MAX_CHAT_FILES ? "too_many_in_chat" : file.size > MAX_UPLOAD_BYTES ? "payload_too_large" : null;
    qc.setQueryData<ChatDraft>(draftKey, (c) => ({ ...(c ?? emptyDraft()), files: [...(c ?? emptyDraft()).files, refused ? { ...base, state: "error", error: refused } : { ...base, state: "uploading" }] }));
    if (refused) return;
    postFile(file).then((a) => {
      if (!qc.getQueryData<ChatDraft>(draftKey)?.files.some((f) => f.id === id)) return discard(a.id);
      patchFile(id, { state: "ready", attachmentId: a.id, mime: a.mime, size: a.size });
    }, (e: unknown) => patchFile(id, { state: "error", error: uploadErrorCode(e) }));
  };
  const attach = (files: File[]) => files.forEach(stage);
  const removeFile = (id: string) => {
    const now = qc.getQueryData<ChatDraft>(draftKey) ?? emptyDraft();
    const attachmentId = now.files.find((f) => f.id === id)?.attachmentId;
    const maybeSent = now.unanswered + (now.pending ? now.submittedText : "");
    if (attachmentId && !maybeSent.includes(attachmentId)) discard(attachmentId);
    updateDraft({ files: now.files.filter((f) => f.id !== id) });
  };
  const read = useMutation({ scope: { id: `dm-read-${agent}` }, mutationFn: (lastReadMessageId: string) => api.put<void>(`${path}/read`, { lastReadMessageId }),
    onSuccess: () => qc.invalidateQueries({ queryKey: dmKeys.threads }) });
  return { messages, summary, draft: draft.data, updateDraft, submit, read, attach, removeFile };
}
