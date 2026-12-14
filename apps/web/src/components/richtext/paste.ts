/* Paste, drop and "Attach" for the editor (PLAN §2a "Client"). One path for all three: `startUploads(files, pos)`.
   Per file the plugin keeps a widget decoration (a blob: preview) at `pos`. A decoration is mapped through every
   transaction by ProseMirror, so it follows the text the user keeps typing and it never enters the document
   JSON. The upload runs one file per request; on success the node is inserted at the decoration's mapped position
   and the decoration goes away in the same transaction; on failure the decoration is dropped and the caller
   toasts `upload.error.<code>`. The blob URL is revoked as soon as the preview is gone. */
import { Extension, type Editor } from "@tiptap/core";
import type { Node as ProseNode } from "@tiptap/pm/model";
import { Plugin, PluginKey, type Transaction } from "@tiptap/pm/state";
import { Decoration, DecorationSet, type EditorView } from "@tiptap/pm/view";
import { attachmentRawPath, postAttachment } from "../../api/attachments";
import { ApiError, isSessionLost, sessionLost } from "../../api/client";
import { ATTACHMENT_ID_RE, countAttachments, IMAGE_MIMES, MAX_ATTACHMENTS } from "./profiles";

/** The server takes 21 MiB (nginx and the gate); the client refuses a little earlier, without a request. */
export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

declare module "@tiptap/core" {
  interface Storage {
    uploads: { start: (files: File[]) => void };
  }
}

export interface UploadedAttachment {
  id: string;
  filename: string;
  mime: string;
  size: number;
  width: number | null;
  height: number | null;
  url: string;
}

export interface UploadHooks {
  /** Number of uploads in flight changed (also fires 0 when the queue drains). */
  onCount: (count: number) => void;
  /** An upload failed; `code` is the API error code, `network`, or `unknown`. */
  onError: (code: string, filename: string) => void;
  /** Text for the placeholder pill. */
  label: (filename: string) => string;
}

interface PlaceholderSpec {
  id: number;
  blobUrl: string;
  side: number;
  key: string;
}
/** `remove` drops a placeholder; `move` re-seats the others of the same batch behind the node just inserted. */
type Meta = { add: { pos: number; deco: Decoration } } | { remove: number; move?: { id: number; pos: number }[] };
const key = new PluginKey<DecorationSet>("uploadPlaceholders");

let nextId = 1;

export function uploadErrorCode(e: unknown): string {
  if (!(e instanceof ApiError)) return "unknown";
  /* nginx answers an oversized body with its own 413 page, not our envelope */
  if (e.status === 413) return "payload_too_large";
  return e.code;
}

/** Text that is really there: Office and browsers put an <img> or a table next to the picture they copy. */
function hasMeaningfulText(data: DataTransfer | null): boolean {
  if (!data) return false;
  if (data.getData("text/plain").trim() !== "") return true;
  const html = data.getData("text/html");
  return html !== "" && (new DOMParser().parseFromString(html, "text/html").body.textContent ?? "").trim() !== "";
}

/** Where a block node goes for a caret at `pos`: behind the text block that holds it (never splitting a code
    block or a list item), or in place of an empty top-level or quoted paragraph. */
function landing(doc: ProseNode, pos: number): { from: number; to: number } {
  const $pos = doc.resolve(Math.min(pos, doc.content.size));
  if (!$pos.parent.isTextblock) return { from: $pos.pos, to: $pos.pos };
  const holder = $pos.node($pos.depth - 1).type.name;
  if ($pos.parent.type.name === "paragraph" && $pos.parent.content.size === 0 && (holder === "doc" || holder === "blockquote")) {
    return { from: $pos.before(), to: $pos.after() };
  }
  const after = $pos.after();
  return { from: after, to: after };
}

export async function postFile(file: File): Promise<UploadedAttachment> {
  const form = new FormData();
  form.append("file", file, file.name || "file");
  const res = await postAttachment<{ attachment: UploadedAttachment }>(form);
  const a = res?.attachment;
  if (!a || !ATTACHMENT_ID_RE.test(a.id)) throw new ApiError(502, "internal_error", "unexpected upload response");
  return a;
}

function placeholderWidget(file: File, blobUrl: string, label: string): HTMLElement {
  const el = document.createElement("span");
  el.className = "upload-pill";
  el.setAttribute("data-upload-placeholder", "");
  el.setAttribute("role", "status");
  el.setAttribute("aria-busy", "true");
  el.contentEditable = "false";
  if (IMAGE_MIMES.has(file.type)) {
    const img = document.createElement("img");
    img.src = blobUrl;
    img.alt = "";
    img.className = "upload-preview";
    el.append(img);
  }
  const text = document.createElement("span");
  text.textContent = label;
  el.append(text);
  return el;
}

function buildNode(editor: Editor, a: UploadedAttachment) {
  const { schema } = editor.state;
  if (IMAGE_MIMES.has(a.mime)) {
    return schema.nodes.image.create({ src: attachmentRawPath(a.id), width: a.width ?? null, height: a.height ?? null });
  }
  return schema.nodes.fileAttachment.create({ attachmentId: a.id, name: a.filename, size: a.size, mime: a.mime });
}

/** `hooks` is a getter so the React side can hand in fresh callbacks without rebuilding the editor. */
export function createUploads(getHooks: () => UploadHooks, maxAttachments: number = MAX_ATTACHMENTS) {
  let queue: Promise<void> = Promise.resolve();
  let inFlight = 0;
  const pending = new Map<number, File>();

  function makeDeco(id: number, pos: number, blobUrl: string): Decoration {
    const file = pending.get(id) as File;
    const spec: PlaceholderSpec = { id, blobUrl, side: -1, key: `upload-${id}` }; // side -1: text typed here stays behind it
    return Decoration.widget(pos, () => placeholderWidget(file, blobUrl, getHooks().label(file.name)), spec);
  }

  function startUploads(editor: Editor, files: File[], pos: number): void {
    const view = editor.view;
    const hooks = getHooks();
    const fits = files.filter((f) => {
      if (f.size <= MAX_UPLOAD_BYTES) return true;
      hooks.onError("payload_too_large", f.name);
      return false;
    });
    const room = Math.max(0, maxAttachments - countAttachments(editor.getJSON()) - pending.size);
    if (fits.length > room) hooks.onError("too_many", "");
    for (const file of fits.slice(0, room)) {
      const id = nextId++;
      const blobUrl = URL.createObjectURL(file);
      pending.set(id, file);
      const deco = makeDeco(id, pos, blobUrl);
      view.dispatch(view.state.tr.setMeta(key, { add: { pos, deco } } satisfies Meta).setMeta("addToHistory", false));
      inFlight += 1;
      getHooks().onCount(inFlight);
      queue = queue.then(() => run(editor, file, id, blobUrl));
    }
  }

  async function run(editor: Editor, file: File, id: number, blobUrl: string): Promise<void> {
    let uploaded: UploadedAttachment | null = null;
    let failure: string | null = null;
    try {
      uploaded = await postFile(file);
    } catch (e) {
      failure = uploadErrorCode(e);
      if (isSessionLost(e)) sessionLost();
    }
    try {
      if (!editor.isDestroyed) {
        const view = editor.view;
        const deco = key.getState(view.state)?.find(undefined, undefined, (s) => s.id === id)[0];
        const tr = view.state.tr;
        const meta: Meta = { remove: id };
        if (uploaded && deco) {
          const at = deco.from;
          const { from, to } = landing(tr.doc, at);
          tr.replaceWith(from, to, buildNode(editor, uploaded));
          /* Files pasted together share one position: the later ones go behind this node, keeping their order. */
          let after = at;
          tr.mapping.maps.forEach((m) => m.forEach((_from, _to, _start, end) => (after = Math.max(after, end))));
          const siblings = key.getState(view.state)?.find(at, at, (s) => s.id !== id) ?? [];
          meta.move = siblings.map((d) => ({ id: d.spec.id as number, pos: after }));
        }
        tr.setMeta(key, meta).setMeta("addToHistory", Boolean(uploaded && deco));
        view.dispatch(tr);
      }
      if (failure) getHooks().onError(failure, file.name);
    } finally {
      pending.delete(id);
      URL.revokeObjectURL(blobUrl);
      inFlight -= 1;
      getHooks().onCount(inFlight);
    }
  }

  const plugin = (editor: Editor) =>
    new Plugin<DecorationSet>({
      key,
      state: {
        init: () => DecorationSet.empty,
        apply(tr: Transaction, set: DecorationSet) {
          const meta = tr.getMeta(key) as Meta | undefined;
          let next = set.map(tr.mapping, tr.doc);
          if (meta && "add" in meta) next = next.add(tr.doc, [meta.add.deco]);
          if (meta && "remove" in meta) {
            next = next.remove(next.find(undefined, undefined, (s) => s.id === meta.remove));
            for (const m of meta.move ?? []) {
              const old = next.find(undefined, undefined, (s) => s.id === m.id);
              next = next.remove(old).add(tr.doc, [makeDeco(m.id, Math.min(m.pos, tr.doc.content.size), old[0]?.spec.blobUrl as string)]);
            }
          }
          return next;
        },
      },
      props: {
        decorations: (state) => key.getState(state),
        handlePaste(view: EditorView, event: ClipboardEvent) {
          const files = Array.from(event.clipboardData?.files ?? []);
          /* A copy from Office carries the picture as a file next to its text or table: keep the text, since
             the file is only a rendering of it. Files alone (a screenshot) are uploaded. */
          if (files.length === 0 || hasMeaningfulText(event.clipboardData)) return false;
          event.preventDefault();
          startUploads(editor, files, view.state.selection.to);
          return true;
        },
        handleDrop(view: EditorView, event: DragEvent, _slice, moved) {
          if (moved) return false; // a node dragged inside the document
          const files = Array.from(event.dataTransfer?.files ?? []);
          if (files.length === 0) return false;
          event.preventDefault();
          const at = view.posAtCoords({ left: event.clientX, top: event.clientY })?.pos ?? view.state.selection.to;
          startUploads(editor, files, at);
          return true;
        },
      },
    });

  return { plugin, startUploads };
}

/** The TipTap extension: `editor.storage.uploads.start(files)` is the entry the Attach button uses. */
export function uploadsExtension(getHooks: () => UploadHooks, maxAttachments: number = MAX_ATTACHMENTS) {
  const uploads = createUploads(getHooks, maxAttachments);
  return Extension.create({
    name: "uploads",
    addStorage() {
      return {
        start: (_files: File[]) => {},
      };
    },
    onCreate() {
      this.storage.start = (files: File[]) => uploads.startUploads(this.editor, files, this.editor.state.selection.to);
    },
    addProseMirrorPlugins() {
      return [uploads.plugin(this.editor)];
    },
  });
}
