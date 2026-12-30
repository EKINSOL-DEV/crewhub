/* The attachments router's api module (`/api/attachments`): the upload, the delete of an unbound draft, and where a stored file is read from. The matching of an
   attachment URL inside a document (the `…/raw` patterns of the editor's schema) stays with the editor (richtext/profiles.ts, ticket/format.ts). */
import { request } from "./client";

/** Where the browser reads an attachment (an image `src`, a download link). */
export const attachmentRawPath = (id: string) => `/api/attachments/${id}/raw`;

/** One file up: the form carries it as `file`; the answer is the server's `{ attachment }`. */
export const postAttachment = <T>(form: FormData) => request<T>("POST", "/api/attachments", form);

/** Removes one file: a draft that was cancelled, or a file of a ticket or a report (`canRemove` says whether this person may). Callers decide what a failure means. */
export const deleteAttachment = (id: string) => request<void>("DELETE", `/api/attachments/${id}`);

/** Is this file gone? Only "not found" says yes: anything else (offline, a busy server) is no answer. The bytes are not read. */
export async function attachmentGone(id: string): Promise<boolean> {
  const stop = new AbortController();
  const res = await fetch(attachmentRawPath(id), { credentials: "same-origin", cache: "no-store", signal: stop.signal });
  stop.abort();
  return res.status === 404;
}
