/* The /setup form's rules and the page's reading of a refusal (CL-43 O2b), pure. The server checks everything again; these only
   say the same thing next to the field, and name one static message per kind of refusal: no message ever carries a server text
   or an input. */
import { ApiError, faultOf } from "../api/client";
import { AGENT_NAME } from "../api/types";

export const TOKEN_RE = /^chs_[A-Za-z0-9_-]{43}$/;
export const ID_RE = AGENT_NAME;
export const RESERVED_IDS = ["system", "legacy-import", "owner-unset"]; // CL-752: and the built-in owner id, which names no one

/* The desktop app hands the one-time code over in the address FRAGMENT (`/setup#code=chs_...`): a fragment is never sent to a server. An `&id=...` part
   (older apps sent the placeholder owner id) is accepted and IGNORED: in the desktop app the id a person chooses for the first account becomes the
   owner id (CL-327), so the field starts empty. Only a well-formed code is taken; anything else in the fragment is ignored. */
export function fromHash(hash: string): { code: string; id: string } | null {
  const match = /^#code=(chs_[A-Za-z0-9_-]{43})(?:&id=([a-z0-9][a-z0-9-]{1,31}))?$/.exec(hash);
  return match ? { code: match[1], id: "" } : null;
}

export interface SetupValues { token: string; id: string; name: string; password: string; repeat: string }
export type Field = "token" | "id" | "name" | "password" | "repeat";

export function setupProblems(v: SetupValues): Partial<Record<Field, true>> {
  const id = v.id.trim().toLowerCase();
  const out: Partial<Record<Field, true>> = {};
  if (!TOKEN_RE.test(v.token.trim())) out.token = true;
  if (!ID_RE.test(id) || RESERVED_IDS.includes(id)) out.id = true;
  if (v.name.trim() === "" || v.name.trim().length > 80) out.name = true;
  if (v.password.length < 8 || v.password.length > 256) out.password = true;
  if (v.repeat !== v.password) out.repeat = true;
  return out;
}

export type SetupFailure =
  | "owner" | "owner_unset" | "setup_token_invalid" | "setup_token_expired" | "setup_done" | "validation" | "payload_too_large" | "too_many_attempts" | "network" | "fault_nothing_saved" | "fault_maybe_saved" | "other";

/** CL-327: the refusal "this installation expects one particular id": the id is read from the error's DETAILS (`expected`), never parsed out of
    the message, and only a well-formed id is taken. null for every other refusal. */
export function expectedOwnerOf(error: unknown): string | null {
  if (!(error instanceof ApiError) || error.code !== "validation_error") return null;
  const d = error.detail as { reason?: unknown; expected?: unknown } | null;
  if (!d || d.reason !== "owner" || typeof d.expected !== "string") return null;
  return ID_RE.test(d.expected) ? d.expected : null;
}

export function setupFailure(error: unknown): SetupFailure {
  if (!(error instanceof ApiError)) return "fault_maybe_saved";
  switch (error.code) {
    case "setup_token_invalid":
    case "setup_token_expired":
    case "setup_done":
    case "payload_too_large":
    case "too_many_attempts":
    case "network":
      return error.code;
    case "validation_error": {
      // CL-752: a server whose configuration names no owner says what to set: its own kind, with the server's sentence as its text (i18n)
      const d = error.detail as { reason?: unknown } | null;
      return d?.reason === "owner_unset" ? "owner_unset" : "validation";
    }
    default:
      return error.status === 413 ? "payload_too_large" : error.status === 429 ? "too_many_attempts" : faultOf(error) ?? "other";
  }
}
