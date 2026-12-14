/* Client mirror of the server profile `ticket` (services/api/src/crewhub_loops/richtext/profiles.py, PLAN §2a).
   The server stays the authority: it rebuilds every node, so this file only has to make the editor produce
   documents the sanitiser accepts (marks and nodes it knows, headings 2–3, attachment sources it can bind). */
import { Image } from "@tiptap/extension-image";
import { TaskItem, TaskList } from "@tiptap/extension-list";
import { Table, TableCell, TableHeader, TableRow } from "@tiptap/extension-table";
import { Placeholder } from "@tiptap/extensions";
import StarterKit from "@tiptap/starter-kit";
import type { AnyExtension, JSONContent } from "@tiptap/react";
import { FileAttachmentNode } from "./FileAttachmentNode";
import { isValidHref } from "./href";
import {
  ATTACHMENT_ID_FLAGS, ATTACHMENT_ID_SOURCE, BODY_KINDS, CONTROL_SOURCE, HEADING_LEVELS as GENERATED_HEADING_LEVELS, IMAGE_SRC_FLAGS, IMAGE_SRC_SOURCE,
  KEPT_ATTRS, LANGUAGE_FLAGS, LANGUAGE_SOURCE, MAX_ALT,
} from "./sanitiser.generated";

export type RichProfile = "ticket";

/* The numbers and pattern sources below are GENERATED from the server's profiles.py (sanitiser.generated.ts, CL-655): `fullmatch` on the server, the anchors here do the same job. */
export const IMAGE_SRC_RE = new RegExp(`^(?:${IMAGE_SRC_SOURCE})$`, IMAGE_SRC_FLAGS);
export const ATTACHMENT_ID_RE = new RegExp(`^(?:${ATTACHMENT_ID_SOURCE})$`, ATTACHMENT_ID_FLAGS);
export { isValidHref, MAX_HREF } from "./href";
const LANGUAGE_RE = new RegExp(`^(?:${LANGUAGE_SOURCE})$`, LANGUAGE_FLAGS);
/** C0 controls and DEL except tab, newline and carriage return (the server refuses them in text, alt, code). `g`: it is only used to replace every one. */
const CONTROL_RE = new RegExp(CONTROL_SOURCE, "g");
export const stripControls = (s: string) => s.replace(CONTROL_RE, "");

export const HEADING_LEVELS = GENERATED_HEADING_LEVELS;
export const MAX_ATTACHMENTS: number = BODY_KINDS.ticket.maxAttachments;
/** The caps of the server's `report` and `report_comment` kinds (profiles.py BODY_KINDS). */
export const REPORT_MAX_ATTACHMENTS: number = BODY_KINDS.report.maxAttachments;
export const REPORT_COMMENT_MAX_ATTACHMENTS: number = BODY_KINDS.report_comment.maxAttachments;

/** Types the server decodes and serves inline; anything else becomes a `fileAttachment`. */
export const IMAGE_MIMES = new Set(["image/png", "image/jpeg", "image/gif", "image/webp"]);

/** `image` restricted to what the server can bind: attrs `src`/`alt` (+ `width`/`height`, which the server
    rewrites), and parsed from pasted HTML only when `src` is one of our own attachment URLs, so a pasted
    `<img src="https://…">` (or a data: URI) is dropped instead of reaching a save that would fail. */
const TicketImage = Image.extend({
  addAttributes() {
    return {
      src: { default: null },
      alt: { default: null },
      width: { default: null },
      height: { default: null },
    };
  },
  parseHTML() {
    return [
      {
        tag: "img[src]",
        getAttrs: (el) => (IMAGE_SRC_RE.test((el as HTMLElement).getAttribute("src") ?? "") ? null : false),
      },
    ];
  },
}).configure({ inline: false, allowBase64: false });

/** A GitHub-style column alignment: `left | center | right`, read from `data-align`, `align` or a text-align style (pasted HTML), never anything else. */
const alignOf = (el: HTMLElement): string | null => {
  const v = (el.getAttribute("data-align") ?? el.getAttribute("align") ?? el.style.textAlign ?? "").toLowerCase();
  return v === "left" || v === "center" || v === "right" ? v : null;
};
const cellAlign = {
  align: { default: null, parseHTML: alignOf, renderHTML: (attrs: Record<string, unknown>) => (attrs.align ? { "data-align": attrs.align } : {}) },
};
/** The server's cells hold paragraphs only (no lists or quotes inside a cell), and keep only `align` (no colspan, rowspan or widths). */
const TicketHeader = TableHeader.extend({ content: "paragraph+", addAttributes() { return { ...this.parent?.(), ...cellAlign }; } });
const TicketCell = TableCell.extend({ content: "paragraph+", addAttributes() { return { ...this.parent?.(), ...cellAlign }; } });

export function extensionsFor(profile: RichProfile, placeholder: string | undefined, extra: AnyExtension[]): AnyExtension[] {
  if (profile !== "ticket") throw new Error(`unknown rich-text profile: ${profile}`);
  return [
    StarterKit.configure({ // includes the trailing paragraph after a block atom (image, file), so the caret always has a line
      heading: { levels: HEADING_LEVELS },
      horizontalRule: false, // not in the server profile
      underline: false, // no underline mark on the server
      link: {
        openOnClick: false,
        autolink: true,
        linkOnPaste: true,
        defaultProtocol: "https",
        HTMLAttributes: { rel: "noopener noreferrer nofollow", target: "_blank" },
        isAllowedUri: (url) => isValidHref(url),
      },
    }),
    TaskList,
    TaskItem.configure({ nested: true }),
    TicketImage,
    Table.configure({ resizable: false }), // CL-234: tables arrive from Markdown; the editor keeps them intact (no toolbar button)
    TableRow,
    TicketHeader,
    TicketCell,
    FileAttachmentNode,
    Placeholder.configure({ placeholder: placeholder ?? "" }),
    ...extra,
  ];
}

function cleanAttrs(type: string | undefined, attrs: Record<string, unknown> | undefined): Record<string, unknown> | undefined {
  const kept = KEPT_ATTRS[type ?? ""] ?? [];
  const out = Object.fromEntries(
    Object.entries(attrs ?? {}).filter(([k, v]) => kept.includes(k) && v !== null && v !== undefined && !(type === "orderedList" && k === "start" && v === 1)),
  );
  if (typeof out.language === "string" && !LANGUAGE_RE.test(out.language)) delete out.language;
  if (typeof out.alt === "string") {
    out.alt = stripControls(out.alt).slice(0, MAX_ALT);
    if (out.alt === "") delete out.alt;
  }
  return Object.keys(out).length > 0 ? out : undefined;
}

/** `getJSON()` as the server wants it: only the attrs it keeps, no `null` attrs, default list start left out. */
export function cleanDoc(node: JSONContent): JSONContent {
  const { attrs, content, marks, ...rest } = node;
  const out: JSONContent = { ...rest };
  if (typeof out.text === "string") out.text = stripControls(out.text);
  const a = cleanAttrs(node.type, attrs);
  if (a) out.attrs = a;
  if (content) out.content = content.map(cleanDoc).filter((c) => !(c.type === "text" && !c.text));
  if (marks) {
    const kept = marks
      .filter((m) => m.type !== "link" || isValidHref(m.attrs?.href))
      .map((m) => {
        const at = cleanAttrs(m.type, m.attrs);
        return at ? { type: m.type, attrs: at } : { type: m.type };
      });
    if (kept.length > 0) out.marks = kept;
  }
  return out;
}

export function countAttachments(node: JSONContent): number {
  return (node.type === "image" || node.type === "fileAttachment" ? 1 : 0) + (node.content ?? []).reduce((n, c) => n + countAttachments(c), 0);
}
