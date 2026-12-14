/* Attachments in the chat (CL-179 part 2): what a pasted, dropped or picked file becomes in the compose draft, and how the ready ones are written into the
   message. The upload itself is the editor's (`postFile`, the same route, gate and limits: 20 MiB, sniffed types); the server binds the files to the message
   in the send transaction (CL-179 part 1) and only the thread's agent and the admins can read them. */
import { attachmentRawPath } from "../../api/attachments";
import { IMAGE_MIMES } from "../richtext/profiles";

/** A chat is not a ticket: ten in one message (the server's hard cap is 50 per text). */
export const MAX_CHAT_FILES = 10;

export type FileState = "uploading" | "ready" | "error";

export interface StagedFile {
  /** Local id of the chip (never sent). */
  id: string;
  name: string;
  size: number;
  mime: string;
  state: FileState;
  /** The server's `at_…` id once uploaded. */
  attachmentId?: string;
  /** `upload.error.<code>` when `state` is `error`. */
  error?: string;
}

const refOf = (f: StagedFile) => attachmentRawPath(String(f.attachmentId));

/** The longest label written into a message. The server stores only the attachment's reference (no label, no name: it reads the name back from the file's own record), so the label is for
    whoever reads the raw text; it stays short, so it can never be a run of 32+ letters and digits that the server's key check would read as a key. The chip and the card show the full name. */
export const MAX_LABEL = 31;

/** A name that is safe inside `![…]` / `[…]`: no brackets, no line breaks, at most MAX_LABEL characters (ending with `…` when it was cut). */
export const label = (name: string): string => {
  const clean = name.replace(/[[\]\r\n]+/g, " ").trim() || "file";
  return clean.length > MAX_LABEL ? `${clean.slice(0, MAX_LABEL - 1).trimEnd()}…` : clean;
};

/** The message text: what was typed, then one line per ready file (an image as `![name](ref)`, any other file as `[name](ref)`), which the server turns into `image` / `fileAttachment` nodes
    (the reference only: the label is not stored) and binds to the message. Text only is sent exactly as typed. */
export function messageMarkdown(text: string, files: StagedFile[]): string {
  const lines = files.filter((f) => f.state === "ready" && f.attachmentId).map((f) => (IMAGE_MIMES.has(f.mime) ? `![${label(f.name)}](${refOf(f)})` : `[${label(f.name)}](${refOf(f)})`));
  return [text.trim(), ...lines].filter(Boolean).join("\n\n");
}

/** Whether the draft can be sent: something to say, nothing still uploading, nothing failed (a failed chip is removed or tried again first). */
export function canSend(text: string, files: StagedFile[]): boolean {
  if (files.some((f) => f.state !== "ready")) return false;
  return text.trim() !== "" || files.length > 0;
}
