/** Everything the Intake screens ask the server. Each call names its project. */
import type {
  IntakeAcceptRequest, IntakeClassesRequest, IntakeDeclineRequest, IntakeEraseRequest, IntakeFileRemoveRequest, IntakeInboxOut, IntakeMessageRequest,
  IntakeModerateRequest, IntakeOwnerNoticesOut, IntakeOwnOut, IntakePolicyOut, IntakePolicyRequest, IntakeReplyRequest,
  IntakePreviewOut, IntakePreviewRequest, IntakePromptRequest, IntakePromptsOut, IntakeRestoreRequest,
  IntakeRefuseReplyRequest, IntakeRefuseRequest, IntakeReviewOut, IntakeScopeRequest, IntakeSubmitRequest, IntakeUploadOut, IntakeVisibilityOut, IntakeVisibilityRequest,
} from "./types";

type Transport = <T>(method: "GET" | "POST" | "PUT", path: string, body?: unknown) => Promise<T>;

export function intakeClient(projectId: string, send: Transport) {
  const root = "/api/intake/" + encodeURIComponent(projectId);
  const post = (path: string, body: unknown) => send<number>("POST", root + path, body);
  return {
    projectId,
    notices: (setting: IntakeOwnerNoticesOut["setting"], before?: number) => {
      const cursor = before === undefined ? "" : "&before=" + before;
      return send<IntakeOwnerNoticesOut>("GET", root + "/owner-notices?setting=" + setting + cursor);
    },
    /** One loose file, for a message that is being written here. */
    upload: (file: File) => {
      const form = new FormData();
      form.append("file", file, file.name || "file");
      return send<IntakeUploadOut>("POST", root + "/files", form);
    },
    own: () => send<IntakeOwnOut>("GET", root + "/requests"),
    submit: (body: IntakeSubmitRequest) => post("/requests", body),
    reply: (id: string, body: IntakeReplyRequest) => post("/requests/" + encodeURIComponent(id) + "/reply", body),
    /** The words of a request, for good, and with `files` every file of it. */
    erase: (id: string, body: IntakeEraseRequest) => send<void>("POST", root + "/requests/" + encodeURIComponent(id) + "/erase", body),
    removeFile: (id: string, fileId: string, body: IntakeFileRemoveRequest) =>
      send<void>("POST", root + "/requests/" + encodeURIComponent(id) + "/files/" + encodeURIComponent(fileId) + "/remove", body),
    withdraw: (id: string) => post("/requests/" + encodeURIComponent(id) + "/withdraw", undefined),
    inbox: () => send<IntakeInboxOut>("GET", root + "/inbox"),
    /** A page of the requests that ended, newest first; `before`: the ones older than this request. */
    closed: (before?: string) =>
      send<IntakeInboxOut>("GET", root + "/inbox?closed=true" + (before === undefined ? "" : "&before=" + encodeURIComponent(before))),
    ask: (body: IntakeMessageRequest) => post("/questions", body),
    note: (body: IntakeMessageRequest) => post("/notes", body),
    clarify: (body: IntakeClassesRequest) => post("/clarifications", body),
    prompts: () => send<IntakePromptsOut>("GET", root + "/prompts"),
    publishPrompt: (body: IntakePromptRequest) => post("/prompts", body),
    restorePrompt: (body: IntakeRestoreRequest) => post("/prompts/restore", body),
    preview: (body: IntakePreviewRequest) => send<IntakePreviewOut>("POST", root + "/prompts/preview", body),
    correct: (body: IntakeClassesRequest) => post("/corrections", body),
    review: (id: string) => send<IntakeReviewOut>("GET", root + "/corrections/" + encodeURIComponent(id)),
    confirm: (body: IntakeScopeRequest) => post("/confirmations", body),
    refuse: (body: IntakeRefuseRequest) => post("/refusals", body),
    /** The caller's own open proposal, before the second person answers it. */
    retract: (body: IntakeScopeRequest) => post("/retractions", body),
    accept: (body: IntakeAcceptRequest) => send<string>("POST", root + "/acceptances", body),
    decline: (body: IntakeDeclineRequest) => post("/declines", body),
    moderate: (body: IntakeModerateRequest) => post("/followups", body),
    /** A reply that asks for something else becomes a request of its own. */
    requestFromReply: (body: IntakeModerateRequest) => post("/followups/new", body),
    refuseReply: (body: IntakeRefuseReplyRequest) => post("/followups/refuse", body),
    history: () => send<IntakePolicyOut[]>("GET", root + "/policies"),
    publish: (body: IntakePolicyRequest) => post("/policies", body),
    visibility: () => send<IntakeVisibilityOut>("GET", root + "/visibility"),
    setVisibility: (body: IntakeVisibilityRequest) => send<number>("PUT", root + "/visibility", body),
  };
}

export type IntakeClient = ReturnType<typeof intakeClient>;
