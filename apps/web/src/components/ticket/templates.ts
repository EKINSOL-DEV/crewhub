/* CL-293: the named ticket templates (GET /api/ticket-templates), the one source of a ticket's sections. A new ticket starts EMPTY (CL-369); a template is inserted from the editor's Templates
   menu as its headings and an empty bullet each; a hint is placeholder text in the editor only and is never stored. */
import type { Kind, TicketTemplate } from "../../api/types";
import type { EditorTemplate } from "../richtext/templateInsert";

/** The sections of a template as document nodes: a heading (level 2) and an empty bullet per section. */
export const templateNodes = (template: TicketTemplate): Record<string, unknown>[] =>
  template.sections.flatMap((s) => [
    { type: "heading", attrs: { level: 2 }, content: [{ type: "text", text: s.title }] },
    { type: "bulletList", content: [{ type: "listItem", content: [{ type: "paragraph" }] }] },
  ]);

/** Heading text -> the hint of that section. */
export const templateHints = (template: TicketTemplate | undefined): Record<string, string> =>
  Object.fromEntries((template?.sections ?? []).filter((s) => s.hint).map((s) => [s.title, s.hint as string]));

/** CL-369: what the editor's Templates menu lists for a ticket of `kind` in a project whose type names `own`: every template, those that fit the kind first (the project type's own before the
    rest of them), then the others in the file's order. */
export function editorTemplates(templates: TicketTemplate[], kind: Kind, own: string | null, chosen: string | null = null): EditorTemplate[] {
  const fits = (x: TicketTemplate) => x.name === chosen || x.kinds.includes(kind);
  const rank = (x: TicketTemplate) => (x.name === chosen ? -1 : fits(x) ? (x.name === own ? 0 : 1) : 2);
  return templates
    .map((x, i) => ({ x, i }))
    .sort((a, b) => rank(a.x) - rank(b.x) || a.i - b.i)
    .map(({ x }) => ({ key: x.name, label: x.label || x.name, fits: fits(x), nodes: templateNodes(x), hints: templateHints(x), ...(x.name === chosen ? { chosen: true } : {}) }));
}

/** CL-373 a: the template name a new ticket carries: the one last chosen in the Templates menu, but only while the description still HAS its sections (every level-2 heading of it is still at the top
    of the document); a person who deleted them started from nothing. */
export function templateKept(doc: Record<string, unknown> | null | undefined, template: EditorTemplate | undefined): boolean {
  if (!doc || !template) return false;
  const top = ((doc as { content?: { type?: string; attrs?: { level?: number }; content?: { text?: string }[] }[] }).content ?? [])
    .filter((n) => n.type === "heading" && n.attrs?.level === 2)
    .map((n) => (n.content ?? []).map((c) => c.text ?? "").join("").trim());
  const wanted = template.nodes.filter((n) => n.type === "heading").map((n) => ((n.content as { text?: string }[])[0]?.text ?? ""));
  return wanted.length > 0 && wanted.every((title) => top.includes(title));
}
