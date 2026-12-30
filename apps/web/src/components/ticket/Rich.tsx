/* Read-only renderer for the `ticket` profile (PLAN §2a): a ProseMirror doc as React elements. Text goes through
   React (no HTML strings); hrefs and image sources are checked against an allow-list. Unknown nodes render their
   children so a newer server profile degrades to plain text instead of nothing. */
import { useQuery } from "@tanstack/react-query";
import { createContext, Fragment, memo, useContext, useMemo, type ReactNode } from "react";
import { attachmentGone, attachmentRawPath } from "../../api/attachments";
import type { RichBody } from "../../api/types";
import { useT } from "../../i18n";
import { linkify } from "../richtext/href";
import { DiagramBudget, DiagramBudgetContext, MermaidBlock } from "../diagram/MermaidBlock";
import { WithTicketKeys } from "./TicketKeyLink";
import { MediaImage } from "./MediaImage";
import { ATTACHMENT_SRC, fmtSize, safeHref } from "./format";

interface Mark {
  type: string;
  attrs?: Record<string, unknown>;
}
interface DocNode {
  type?: string;
  text?: string;
  attrs?: Record<string, unknown>;
  marks?: Mark[];
  content?: DocNode[];
}

/* One anchor for every link in the view, the same attributes as the editor's link. */
function Anchor({ href, children }: { href: string; children: ReactNode }) {
  return <a href={href} target="_blank" rel="noopener noreferrer nofollow">{children}</a>;
}

/** Plain text with its bare http(s) URLs as links. Nodes only, never HTML. */
export function Linkified({ text }: { text: string }) {
  return linkify(text).map((run, i) => (run.href ? <Anchor key={i} href={run.href}>{run.text}</Anchor> : <WithTicketKeys key={i} text={run.text} />));
}

function withMarks(text: ReactNode, marks: Mark[] | undefined): ReactNode {
  let out: ReactNode = text;
  for (const m of marks ?? []) {
    if (m.type === "bold") out = <strong>{out}</strong>;
    else if (m.type === "italic") out = <em>{out}</em>;
    else if (m.type === "strike") out = <s>{out}</s>;
    else if (m.type === "code") out = <code>{out}</code>;
    else if (m.type === "link") {
      const href = safeHref(m.attrs?.href);
      if (href) out = <Anchor href={href}>{out}</Anchor>;
    }
  }
  return out;
}

const cellAlign = (node: DocNode): "left" | "center" | "right" | undefined => {
  const a = node.attrs?.align;
  return a === "left" || a === "center" || a === "right" ? a : undefined;
};

/* The files that the page's own list names (CL-966). A text can show one that was removed: only a file outside this list is asked for, and only "not found" says so. No list: nothing is asked. */
const FilesHere = createContext<ReadonlySet<string> | null>(null);

export function FilesOf({ attachments, children }: { attachments: { id: string }[]; children: ReactNode }) {
  const ids = attachments.map((a) => a.id).join(" ");
  return <FilesHere.Provider value={useMemo(() => new Set(ids.split(" ")), [ids])}>{children}</FilesHere.Provider>;
}

function Asked({ id, gone, children }: { id: string; gone: ReactNode; children: ReactNode }) {
  const answer = useQuery({ queryKey: ["attachment-gone", id], queryFn: () => attachmentGone(id), staleTime: Infinity, retry: false });
  return answer.data ? gone : children;
}

function IfThere({ id, gone, children }: { id: string; gone: ReactNode; children: ReactNode }) {
  const here = useContext(FilesHere);
  return here === null || here.has(id) ? children : <Asked id={id} gone={gone}>{children}</Asked>;
}

/* The chat's narrow window (CL-180): its diagrams are the compact card and draw lazily. */
const Compact = createContext(false);

function Nodes({ nodes }: { nodes: DocNode[] | undefined }) {
  return (nodes ?? []).map((n, i) => <Node key={i} node={n} />);
}

function Node({ node }: { node: DocNode }) {
  const { t } = useT();
  const kids = <Nodes nodes={node.content} />;
  const compact = useContext(Compact);
  switch (node.type) {
    case "text": {
      const marks = node.marks ?? [];
      const text = node.text ?? "";
      if (marks.some((m) => m.type === "link" || m.type === "code")) return <>{withMarks(text, marks)}</>;
      // Old stored docs hold bare URLs as plain text: link them here, inside the other marks.
      return (
        <>
          {linkify(text).map((run, i) => {
            // a URL is one link; the rest of the text gets its ticket keys as links (CL-114), inside the other marks
            const inner = run.href ? withMarks(run.text, marks) : withMarks(<WithTicketKeys text={run.text} />, marks);
            return run.href ? <Anchor key={i} href={run.href}>{inner}</Anchor> : <Fragment key={i}>{inner}</Fragment>;
          })}
        </>
      );
    }
    case "paragraph":
      return <p>{kids}</p>;
    case "heading":
      return Number(node.attrs?.level) === 2 ? <h2>{kids}</h2> : <h3>{kids}</h3>;
    case "hardBreak":
      return <br />;
    case "bulletList":
      return <ul>{kids}</ul>;
    case "orderedList":
      return <ol start={Number(node.attrs?.start) > 1 ? Number(node.attrs?.start) : undefined}>{kids}</ol>;
    case "listItem":
      return <li>{kids}</li>;
    case "taskList":
      return <ul className="task-list">{kids}</ul>;
    case "taskItem": {
      const checked = node.attrs?.checked === true;
      return (
        <li data-checked={checked ? "true" : undefined}>
          {/* Read-only rendering of a task item: a display checkbox, not a control (no primitive applies). */}
          <input type="checkbox" checked={checked} disabled readOnly aria-label={checked ? t("ticket.task.done") : t("ticket.task.open")} />
          <span>{kids}</span>
        </li>
      );
    }
    case "blockquote":
      return <blockquote>{kids}</blockquote>;
    case "codeBlock": {
      const code = (node.content ?? []).map((n) => n.text ?? "").join("");
      if (node.attrs?.language === "mermaid" && code.trim() !== "") return <MermaidBlock source={code} compact={compact} />; // CL-122: drawn as a diagram, its source one click away
      return <pre><code>{code}</code></pre>; // literal: never linkified
    }
    case "horizontalRule":
      return <hr />;
    case "table": {
      /* CL-234: a GitHub-style table inside the text column; it scrolls sideways on its own when it is wider than the column (a focusable region, so the keyboard can scroll it too). A first row of header cells is the thead. */
      const rows = node.content ?? [];
      const headed = rows.length > 1 && (rows[0].content ?? []).length > 0 && (rows[0].content ?? []).every((c) => c.type === "tableHeader");
      return (
        <div className="prose-table" role="region" aria-label={t("ticket.table.label")} tabIndex={0}>
          <table>
            {headed ? <thead><Node node={rows[0]} /></thead> : null}
            <tbody><Nodes nodes={headed ? rows.slice(1) : rows} /></tbody>
          </table>
        </div>
      );
    }
    case "tableRow":
      return <tr>{kids}</tr>;
    case "tableHeader":
      return <th scope="col" data-align={cellAlign(node)}>{kids}</th>;
    case "tableCell":
      return <td data-align={cellAlign(node)}>{kids}</td>;
    case "image": {
      const src = typeof node.attrs?.src === "string" ? node.attrs.src : "";
      if (!ATTACHMENT_SRC.test(src)) return null;
      const alt = typeof node.attrs?.alt === "string" ? node.attrs.alt : "";
      if (compact) return <MediaImage src={src} alt={alt} width={Number(node.attrs?.width) || undefined} height={Number(node.attrs?.height) || undefined} />;
      return (
        <IfThere id={src.split("/")[3]} gone={<p className="muted">{t("media.unavailable")}{alt ? `: ${alt}` : ""}</p>}>
        <figure>
          {/* Plain anchor like every link in prose (an inline link, not a control): the authenticated file, full size, in a new tab. */}
          <a href={src} target="_blank" rel="noopener noreferrer" title={t("ticket.image.open")}>
            <img src={src} alt={alt} loading="lazy" width={Number(node.attrs?.width) || undefined} height={Number(node.attrs?.height) || undefined} />
          </a>
          {alt ? <figcaption>{alt}</figcaption> : null}
        </figure>
        </IfThere>
      );
    }
    case "fileAttachment": {
      const id = typeof node.attrs?.attachmentId === "string" ? node.attrs.attachmentId : "";
      if (!/^at_[0-9A-Z]{12}$/.test(id)) return null;
      const size = Number(node.attrs?.size);
      const name = String(node.attrs?.name ?? t("ticket.files.title"));
      return (
        <IfThere id={id} gone={<p className="muted">{t("ticket.files.unavailable")}: {name}</p>}>
          <p>
            <a href={attachmentRawPath(id)} download>{name}</a>
            {size > 0 ? <span className="muted"> · {fmtSize(size)}</span> : null}
          </p>
        </IfThere>
      );
    }
    default:
      return <>{kids}</>;
  }
}

/* Memoised: the chat re-renders on every keystroke of the draft, and a thread of long messages with diagrams must not re-render with it. */
export const RichView = memo(function RichView({ body, className = "prose", compact = false }: { body: RichBody | null; className?: string; compact?: boolean }) {
  const budget = useMemo(() => new DiagramBudget(), []);
  if (!body) return null;
  return (
    <div className={className}>
      <Compact.Provider value={compact}>
        <DiagramBudgetContext.Provider value={compact ? budget : null}>
          <Nodes nodes={(body.doc as DocNode).content} />
        </DiagramBudgetContext.Provider>
      </Compact.Provider>
    </div>
  );
});

export function isEmptyDoc(doc: { doc: Record<string, unknown> } | null): boolean {
  const walk = (n: DocNode): boolean => (n.text ?? "").trim() !== "" || n.type === "image" || n.type === "fileAttachment" || (n.content ?? []).some(walk);
  return !doc || !walk(doc.doc as DocNode);
}
