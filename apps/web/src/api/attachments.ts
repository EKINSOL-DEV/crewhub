/* The attachments router's api module (`/api/attachments`): the upload, the delete of an unbound draft, and where a stored file is read from. The matching of an
   attachment URL inside a document (the `…/raw` patterns of the editor's schema) stays with the editor (richtext/profiles.ts, ticket/format.ts). */
import { request } from "./client";

/** Where the browser reads an attachment (an image `src`, a download link). */
export const attachmentRawPath = (id: string) => `/api/attachments/${id}/raw`;

/** One file up: the form carries it as `file`; the answer is the server's `{ attachment }`. */
export const postAttachment = <T>(form: FormData) => request<T>("POST", "/api/attachments", form);

/** Deletes an attachment that no ticket or message holds (a draft that was cancelled). Callers decide what a failure means. */
export const deleteAttachment = (id: string) => request<void>("DELETE", `/api/attachments/${id}`);
