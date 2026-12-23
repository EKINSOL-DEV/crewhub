/** Everything the Intake screens ask the server. Each call names its project. */
import type {
  IntakeAcceptRequest, IntakeClassesRequest, IntakeDeclineRequest, IntakeMessageOut, IntakeMessageRequest,
  IntakeModerateRequest, IntakeOwnerNoticesOut, IntakePolicyOut, IntakePolicyRequest, IntakeReplyRequest, IntakeRequestOut,
  IntakePreviewOut, IntakePreviewRequest, IntakePromptRequest, IntakePromptsOut, IntakeRestoreRequest,
  IntakeRefuseRequest, IntakeReviewOut, IntakeScopeRequest, IntakeSubmitRequest, IntakeTriageOut, IntakeUploadOut, IntakeVisibilityRequest,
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
    own: () => send<IntakeRequestOut[]>("GET", root + "/requests"),
    submit: (body: IntakeSubmitRequest) => post("/requests", body),
    reply: (id: string, body: IntakeReplyRequest) => post("/requests/" + encodeURIComponent(id) + "/reply", body),
    ticketFollowups: (ticketId: string) =>
      send<IntakeMessageOut[]>("GET", root + "/tickets/" + encodeURIComponent(ticketId) + "/follow-ups"),
    inbox: () => send<IntakeTriageOut[]>("GET", root + "/inbox"),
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
    accept: (body: IntakeAcceptRequest) => send<string>("POST", root + "/acceptances", body),
    decline: (body: IntakeDeclineRequest) => post("/declines", body),
    moderate: (body: IntakeModerateRequest) => post("/followups", body),
    history: () => send<IntakePolicyOut[]>("GET", root + "/policies"),
    publish: (body: IntakePolicyRequest) => post("/policies", body),
    visibility: () => send<IntakeVisibilityRequest>("GET", root + "/visibility"),
    setVisibility: (body: IntakeVisibilityRequest) => send<number>("PUT", root + "/visibility", body),
  };
}

export type IntakeClient = ReturnType<typeof intakeClient>;
