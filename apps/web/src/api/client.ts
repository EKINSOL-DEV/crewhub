/* Fetch wrapper: same-origin cookies, JSON in and out, the error envelope as
   ApiError. FormData and Blob bodies go through untouched (the browser sets Content-Type and the boundary).
   `sessionLost()` is the one way to say "the server no longer knows this session": AppProviders registers what
   happens (drop cached data, show /login); stream.ts calls it when the event stream answers 401. */
import type { ApiErrorCode } from "./types";

export class ApiError extends Error {
  status: number;
  code: ApiErrorCode | "network";
  detail: unknown;
  /** The HTTP method of the failed request (set by `request`); the retry policy retries only a GET. */
  method = "";
  constructor(status: number, code: ApiError["code"], message: string, detail: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

/** CL-681: the server's own sentence when a NEW name was refused because it looks like a key (`validation_error`, reason
    `name_key_like` only, a word of its own: every other refusal keeps its toast; the sentence names the kind, never the name), else `null`. A form shows it and keeps the typed name. */
export function nameKeyLikeRefusal(error: unknown): string | null {
  return error instanceof ApiError && error.code === "validation_error" && (error.detail as { reason?: unknown } | null)?.reason === "name_key_like" ? error.message : null;
}

/** CL-856: the server's own sentence for refusals that say what a person can do: a project's rule for a status change
    (`forbidden`, reason `status_rule`: another column may still be open) and a kind that is written wrong
    (`validation_error`, reason `kind_name`), or that a requester can send nothing any more (`cannot_ask`). Else `null`. */
export function intakeRefusal(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null;
  const reason = (error.detail as { reason?: unknown } | null)?.reason;
  return (error.code === "forbidden" && reason === "status_rule") || (error.code === "validation_error" && reason === "kind_name") || (error.code === "unavailable" && reason === "standstill") || (error.code === "forbidden" && reason === "cannot_ask") ? error.message : null;
}

/** CL-963: signed out in this browser, but the server could not save that. */
export const signedOutNotSaved = (error: unknown): boolean =>
  error instanceof ApiError && error.code === "unavailable" && (error.detail as { reason?: unknown } | null)?.reason === "signed_out_not_saved";

/** The server's own sentence when somebody's access should have ended and nothing was saved: it has NOT ended, and what helps now. Else `null`. */
export function accessStays(error: unknown): string | null {
  return error instanceof ApiError && (error.code === "disk_full" || error.code === "fault_nothing_saved") && (error.detail as { reason?: unknown } | null)?.reason === "access_stays" ? error.message : null;
}

/** The server's own sentence for two reasons of a `conflict`, else `null` (every other 409 keeps its toast). `no_claiming_host`
    (CL-731): a lead start that no computer can ever claim; the sentence names the project and what to change. `not_paused`
    (CL-862): "Try again" for a plugin that is asked already, because somebody else was first. */
export function noClaimingHostRefusal(error: unknown): string | null {
  const reason = error instanceof ApiError && error.code === "conflict" ? (error.detail as { reason?: unknown } | null)?.reason : null;
  return reason === "no_claiming_host" || reason === "not_paused" ? (error as ApiError).message : null;
}

/** CL-624 step 3: the server's own sentence when a TYPED text was refused (`text_key_like`: it names the kind and the place, never the
    value), else `null`. A form shows it and keeps what was typed. */
export function typedTextRefusal(error: unknown): string | null {
  return error instanceof ApiError && error.code === "text_key_like" ? error.message : null;
}

/** What the server or the page knows after a write that failed on a fault: nothing was saved, or doubt; and the same two when the disk of the server is full (CL-963). */
export type Fault = "fault_nothing_saved" | "fault_maybe_saved" | "disk_full" | "disk_full_maybe_saved";
const KNOWN_FAULTS: readonly string[] = ["fault_nothing_saved", "disk_full", "disk_full_maybe_saved"];
export const isFault = (word: string): word is Fault => word === "fault_maybe_saved" || KNOWN_FAULTS.includes(word);
/** Whether the change may have been saved after all: then a title never says that it failed. */
export const maybeSaved = (word: string): boolean => word === "fault_maybe_saved" || word === "disk_full_maybe_saved";

/** What is known after a write that got no refusal: the server's own word that nothing was saved, or doubt (another fault, a lost connection, an error of the page itself). `null` for a refusal:
    then nothing was saved. */
export function faultOf(error: unknown): Fault | null {
  if (error instanceof ApiError && error.status > 0 && error.status < 500) return null;
  return error instanceof ApiError && KNOWN_FAULTS.includes(error.code) ? (error.code as Fault) : "fault_maybe_saved";
}

/** The message key after a write that failed: `refused` when the server refused it, else what is known after the fault. */
export function failureKey(error: unknown, refused: string): string {
  const fault = faultOf(error);
  return fault ? `error.${fault}` : refused;
}

/** Builds the ApiError for a non-ok response (reads the body once; a body that is not the envelope is tolerated). */
export async function toApiError(res: Response): Promise<ApiError> {
  let data: unknown = null;
  try {
    data = JSON.parse(await res.text());
  } catch {
    data = null;
  }
  const err = (data as { error?: { code?: ApiErrorCode; message?: string; detail?: unknown } } | null)?.error;
  return new ApiError(res.status, err?.code ?? "internal_error", err?.message ?? res.statusText, err?.detail ?? null);
}

/* -- session loss ---------------------------------------------------------------------------- */
let onSessionLost: (() => void) | null = null;
export function setSessionLostHandler(fn: (() => void) | null) {
  onSessionLost = fn;
}
export function sessionLost() {
  onSessionLost?.();
}
/* -- done, but not in the history ------------------------------------------------------------- */
let onNotInHistory: (() => void) | null = null;
/** What says it to the person (the toasts): the change is saved, and the server could not write its history line. */
export function setNotInHistoryHandler(fn: (() => void) | null) {
  onNotInHistory = fn;
}
/** A 401 that means "signed out". bad_credentials is a wrong password typed into a signed-in form; login_ended is the TERMINAL's login that died (Approve on a card of a login that ended): the
    browser session is fine. */
export function isSessionLost(e: unknown): boolean {
  const code: string = e instanceof ApiError ? e.code : "";
  return e instanceof ApiError && e.status === 401 && code !== "bad_credentials" && code !== "login_ended";
}

/** The answers a deploy's short API gap gives: a bad gateway, unavailable or timeout, or no answer at all. */
const GAP_STATUSES = new Set([0, 502, 503, 504]);
const GAP_RETRIES = 2;

/** Query retry policy: a GET that fails with a 502, 503, 504 or a network error is retried twice (see `retryDelay`).
    Anything else, and any non-GET request, is never retried. */
export function shouldRetry(failures: number, e: unknown): boolean {
  return e instanceof ApiError && e.method === "GET" && GAP_STATUSES.has(e.status) && failures < GAP_RETRIES;
}

/** The retry rule of a query that is not worth a gap retry: once, and never for an answer the server gave (a status below 500 is its word, not a failure to reach it). */
export function retryOnce(failures: number, e: unknown): boolean {
  return !(e instanceof ApiError && e.status < 500) && failures < 1;
}

/** About 1 s before the first retry, 2 s before the second, so a 2 s gap is bridged. */
export function retryDelay(failures: number): number {
  return 1000 * 2 ** failures;
}

export async function request<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const raw = body instanceof FormData || body instanceof Blob;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined && !raw) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      credentials: "same-origin",
      headers,
      signal,
      body: body === undefined ? undefined : raw ? (body as BodyInit) : JSON.stringify(body),
    });
  } catch (e) {
    throw Object.assign(new ApiError(0, "network", e instanceof Error ? e.message : "network error"), { method });
  }
  if (!res.ok) throw Object.assign(await toApiError(res), { method });
  if (res.headers?.get("X-Crewhub-Not-In-History")) onNotInHistory?.();
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  return (text ? JSON.parse(text) : null) as T;
}

export const api = {
  /* `signal` is optional: a query that may be dropped before it answers (the board peek) passes React Query's. */
  get: <T>(path: string, signal?: AbortSignal) => request<T>("GET", path, undefined, signal),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body === undefined ? {} : body),
  patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body),
  del: <T>(path: string) => request<T>("DELETE", path),
};
