/* TipTap editor for the `ticket` profile (PLAN §2a). Props:
   `{value, onChange, profile, placeholder, onUploadingChange}`. Storage is TipTap JSON in the `{v:1, profile, doc}`
   envelope, never HTML. Toolbar buttons are the kit's Button/Menu markup; uploads live in paste.ts. */
import { EditorContent, useEditor, type Editor, type JSONContent } from "@tiptap/react";
import { useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, type ChangeEvent, type MouseEvent, type ReactNode, type Ref } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { activeMermaidBlock } from "../diagram/activeBlock";
import { DiagramPreview } from "../diagram/DiagramPreview";
import { Button, Field, Menu, type MenuItem } from "../primitives";
import { useToast } from "../Toast";
import { CodeLanguageMenu, toggleDiagram } from "./CodeLanguageMenu";
import { uploadsExtension, type UploadHooks } from "./paste";
import { sectionHintsExtension } from "./sectionHints";
import { withTemplate, type EditorTemplate } from "./templateInsert";
import { cleanDoc, extensionsFor, isValidHref, MAX_ATTACHMENTS, stripControls, type RichProfile } from "./profiles";
import { ToolIcon } from "./ToolIcon";
import "./richtext.css";

export type { RichProfile };

export interface RichDoc {
  v: 1;
  profile: RichProfile;
  doc: Record<string, unknown>;
}

/** An empty envelope: what a page sends to clear a rich text (the server stores an empty document as none), and what a new one starts from. */
export const EMPTY_RICH_DOC: RichDoc = { v: 1, profile: "ticket", doc: { type: "doc", content: [{ type: "paragraph" }] } };

/** CL-687 step 5: what a page can ask of an editor it holds a `ref` to. `focus` puts the caret in the editor's own editable element (the one ProseMirror owns); it answers false while there is no such element yet
    (the editor builds itself a moment after it mounts), so a caller that must wait can try again. `scrollIntoView` scrolls that element first. */
export interface RichTextEditorHandle {
  focus: (options?: { scrollIntoView?: ScrollIntoViewOptions }) => boolean;
}

export interface RichTextEditorProps {
  ref?: Ref<RichTextEditorHandle>;
  value: RichDoc | null;
  onChange: (value: RichDoc) => void;
  profile: RichProfile;
  placeholder?: string;
  onUploadingChange?: (uploading: boolean) => void;
  /** False: no Attach button, no paste/drop uploads (release notes carry no attachments). Default true. */
  attachments?: boolean;
  /** The most attachments (images and files) one document may hold; the editor stops taking uploads at it. Default 50 (the ticket's cap); a report passes 10, a report comment 5, the server's caps. */
  maxAttachments?: number;
  /** CL-293: heading text -> a hint drawn in the empty first bullet under that heading (a template's sections); never part of the document. */
  sectionHints?: Record<string, string>;
  /** CL-369: the templates the toolbar's Templates menu offers (in this order, fitting ones first). Absent: no Templates button. Picking one adds its sections after what is there; text is never replaced. */
  templates?: EditorTemplate[];
  /** CL-373 a: told which template (its key = its name) was just inserted. */
  onTemplate?: (key: string) => void;
}

const EMPTY_DOC = { type: "doc", content: [{ type: "paragraph" }] };
const UPLOAD_ERROR_CODES = new Set(["length_required", "payload_too_large", "unsupported_media_type", "upload_busy", "upload_rate", "disk_low", "too_many", "network", "image_check_unavailable"]);

/** The error code that names the toast string: a code we have text for, else `unknown`. */
export function uploadErrorKey(code: string): string {
  return `upload.error.${UPLOAD_ERROR_CODES.has(code) ? code : "unknown"}`;
}

function ToolButton({ label, children, active, run }: { label: string; children: ReactNode; active?: boolean; run: () => void }) {
  return (
    <Button
      variant="toolbar"
      aria-label={label}
      title={label}
      pressed={active ?? false}
      /* mousedown would move focus (and the selection) out of the editor before the command runs. */
      onMouseDown={(e: MouseEvent) => e.preventDefault()}
      onClick={run}
    >
      {children}
    </Button>
  );
}

const Letter = ({ children, style }: { children: string; style?: string }) => (
  <span aria-hidden="true" className={`tool-glyph ${style ?? ""}`}>{children}</span>
);

/** The link address row: in normal flow under the toolbar, so it can never leave the editor (375px included). */
function LinkBar({ editor, onClose }: { editor: Editor; onClose: () => void }) {
  const { t } = useT();
  const bar = useRef<HTMLDivElement>(null);
  const [url, setUrl] = useState((editor.getAttributes("link").href as string | undefined) ?? "");
  const [invalid, setInvalid] = useState(false);
  const active = editor.isActive("link");

  const close = (refocus: boolean) => {
    onClose();
    if (refocus) editor.commands.focus();
  };
  useEffect(() => {
    const onDown = (e: Event) => {
      const target = e.target as Node;
      /* the toolbar's own Link button toggles the bar itself */
      if (!bar.current?.contains(target) && !(target as Element).closest?.('[data-tool="link"]')) onClose();
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [onClose]);

  function apply() {
    const raw = url.trim();
    if (!raw) {
      editor.chain().focus().extendMarkRange("link").unsetLink().run();
      return close(false);
    }
    const href = /^(?:https?:\/\/|mailto:)/i.test(raw) ? raw : `https://${raw}`;
    if (!isValidHref(href)) return setInvalid(true);
    editor.chain().focus().extendMarkRange("link").setLink({ href }).run();
    close(false);
  }
  return (
    <div
      className="link-bar"
      ref={bar}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation();
          close(true);
        } else if (e.key === "Enter") {
          e.preventDefault();
          e.stopPropagation();
          apply();
        }
      }}
      onBlur={(e) => {
        /* focus left the bar for somewhere outside it (Tab away): close without stealing focus back */
        if (!e.currentTarget.contains(e.relatedTarget as Node | null) && e.relatedTarget && !(e.relatedTarget as Element).closest?.('[data-tool="link"]')) onClose();
      }}
    >
      <Field
        inline
        hideLabel
        className="link-field"
        label={t("editor.link.url")}
        type="text"
        inputMode="url"
        aria-invalid={invalid || undefined}
        aria-describedby={invalid ? "link-error" : undefined}
        value={url}
        onChange={(e) => {
          setUrl(e.target.value);
          setInvalid(false);
        }}
        autoFocus
      />
      <Button variant="primary" size="sm" onClick={apply}>{t("editor.link.apply")}</Button>
      {active ? (
        <Button variant="ghost" size="sm" onClick={() => { editor.chain().focus().extendMarkRange("link").unsetLink().run(); close(false); }}>
          {t("editor.link.remove")}
        </Button>
      ) : null}
      {invalid ? <span id="link-error" className="link-error" role="alert">{t("editor.link.invalid")}</span> : null}
    </div>
  );
}

/** The Templates menu's rows: the fitting templates under one heading, the others under another (a heading only when both exist). */
function templateItems(templates: EditorTemplate[], fitsLabel: string, othersLabel: string, chosenHint: string): MenuItem[] {
  const fits = templates.filter((x) => x.fits);
  const others = templates.filter((x) => !x.fits);
  const rows = (list: EditorTemplate[]): MenuItem[] => list.map((x) => ({ value: x.key, label: x.label, ...(x.chosen ? { hint: chosenHint } : {}) }));
  return fits.length > 0 && others.length > 0 ? [{ group: fitsLabel }, ...rows(fits), { group: othersLabel }, ...rows(others)] : rows(templates);
}

function Toolbar({ editor, onAttach, templates, onTemplate }: { editor: Editor; onAttach?: () => void; templates?: EditorTemplate[]; onTemplate?: (template: EditorTemplate) => void }) {
  const { t } = useT();
  const [linkOpen, setLinkOpen] = useState(false);
  const closeLink = useCallback(() => setLinkOpen(false), []);
  const c = () => editor.chain().focus();
  const level = editor.isActive("heading", { level: 2 }) ? "2" : editor.isActive("heading", { level: 3 }) ? "3" : "p";
  const styles = [
    { value: "p", text: t("editor.paragraph") },
    { value: "2", text: t("editor.heading2") },
    { value: "3", text: t("editor.heading3") },
  ];
  return (
    <>
      <div className="toolbar" role="toolbar" aria-label={t("editor.toolbar")}>
        <Menu
          name={t("editor.heading")}
          initialFocus="checked"
          trigger={{ variant: "ghost", label: (
              <>
                <ToolIcon name="text" />
              </>
            ), caret: true, ariaLabel: `${t("editor.heading")}: ${styles.find((s) => s.value === level)?.text ?? ""}` }}
          items={styles.map((s) => ({ value: s.value, label: s.text, checked: s.value === level }))}
          onSelect={(it) => {
            if (!("value" in it) || it.checked || it.value === undefined) return;
            if (it.value === "p") c().setParagraph().run();
            else c().setHeading({ level: Number(it.value) as 2 | 3 }).run();
          }}
        />
        <span className="toolbar-sep" />
        <ToolButton label={t("editor.bold")} active={editor.isActive("bold")} run={() => c().toggleBold().run()}><Letter style="is-bold">B</Letter></ToolButton>
        <ToolButton label={t("editor.italic")} active={editor.isActive("italic")} run={() => c().toggleItalic().run()}><Letter style="is-italic">I</Letter></ToolButton>
        <ToolButton label={t("editor.strike")} active={editor.isActive("strike")} run={() => c().toggleStrike().run()}><Letter style="is-strike">S</Letter></ToolButton>
        <ToolButton label={t("editor.code")} active={editor.isActive("code")} run={() => c().toggleCode().run()}><ToolIcon name="code" /></ToolButton>
        <span data-tool="link" className="tool-slot">
          <ToolButton
            label={t("editor.link")}
            active={editor.isActive("link")}
            run={() => setLinkOpen((o) => !o)}
          >
            <Icon name="link" size="sm" />
          </ToolButton>
        </span>
        <span className="toolbar-sep" />
        <ToolButton label={t("editor.bullets")} active={editor.isActive("bulletList")} run={() => c().toggleBulletList().run()}><ToolIcon name="bullets" /></ToolButton>
        <ToolButton label={t("editor.numbers")} active={editor.isActive("orderedList")} run={() => c().toggleOrderedList().run()}><ToolIcon name="numbers" /></ToolButton>
        <ToolButton label={t("editor.tasks")} active={editor.isActive("taskList")} run={() => c().toggleTaskList().run()}><ToolIcon name="tasks" /></ToolButton>
        <ToolButton label={t("editor.quote")} active={editor.isActive("blockquote")} run={() => c().toggleBlockquote().run()}><ToolIcon name="quote" /></ToolButton>
        <ToolButton label={t("editor.codeBlock")} active={editor.isActive("codeBlock")} run={() => c().toggleCodeBlock().run()}><ToolIcon name="codeBlock" /></ToolButton>
        {editor.isActive("codeBlock") ? <CodeLanguageMenu editor={editor} /> : null}
        <ToolButton label={t("editor.diagram")} active={editor.isActive("codeBlock", { language: "mermaid" })} run={() => toggleDiagram(editor)}><ToolIcon name="diagram" /></ToolButton>
        {templates && templates.length > 0 && onTemplate ? (
          <>
            <span className="toolbar-sep" />
            <Menu
              name={t("editor.templates")}
              trigger={{ variant: "ghost", size: "sm", label: t("editor.templates"), caret: true }}
              items={templateItems(templates, t("editor.templates.fits"), t("editor.templates.others"), t("editor.templates.chosen"))}
              onSelect={(it) => {
                const picked = "value" in it ? templates.find((x) => x.key === it.value) : undefined;
                if (picked) onTemplate(picked);
              }}
            />
          </>
        ) : null}
        {onAttach ? (
          <>
            <span className="toolbar-sep" />
            <Button variant="ghost" size="sm" icon={<Icon name="plus" size="sm" />} onMouseDown={(e) => e.preventDefault()} onClick={onAttach} aria-label={t("editor.attach.label")}>
              {t("editor.attach")}
            </Button>
          </>
        ) : null}
      </div>
      {linkOpen ? <LinkBar editor={editor} onClose={closeLink} /> : null}
    </>
  );
}

export function RichTextEditor({ ref, value, onChange, profile, placeholder, onUploadingChange, attachments = true, maxAttachments, sectionHints, templates, onTemplate }: RichTextEditorProps) {
  const { t } = useT();
  const { toast } = useToast();
  const fileInput = useRef<HTMLInputElement>(null);
  const lastEmitted = useRef<RichDoc | null>(null);
  const insertedHints = useRef<Record<string, string>>({}); // the hints of the templates inserted so far (CL-369)

  /* The editor is built once; callbacks reach it through this ref so it never has to be rebuilt. */
  const live = useRef({ onChange, onUploadingChange, t, toast, profile, sectionHints });
  useEffect(() => {
    live.current = { onChange, onUploadingChange, t, toast, profile, sectionHints };
  });

  const hintsNow = useCallback(() => ({ ...live.current.sectionHints, ...insertedHints.current }), []);
  const extensions = useMemo(() => {
    const hooks = (): UploadHooks => ({
      onCount: (n) => live.current.onUploadingChange?.(n > 0),
      onError: (code) => live.current.toast(code === "too_many" ? live.current.t("editor.tooMany", { max: maxAttachments ?? MAX_ATTACHMENTS }) : live.current.t(uploadErrorKey(code))),
      label: (name) => live.current.t("editor.uploading", { name }),
    });
    return extensionsFor(profile, placeholder, [...(attachments ? [uploadsExtension(hooks, maxAttachments)] : []), sectionHintsExtension(hintsNow)]);
  }, [profile, placeholder, attachments, maxAttachments, hintsNow]);

  const editor = useEditor(
    {
      extensions,
      shouldRerenderOnTransaction: true, // the toolbar shows the active marks
      content: (value?.doc as JSONContent | undefined) ?? EMPTY_DOC,
      editorProps: {
        attributes: { role: "textbox", "aria-multiline": "true", "aria-label": placeholder ?? "", class: "editor-content prose" },
        /* Mod-Enter belongs to the host form (the composer sends on it); TipTap would also insert a hard break.
           Shift-Enter still makes one. Returning true only stops ProseMirror's own handling: the event still
           bubbles to the host's handler. */
        transformPastedText: (text) => stripControls(text), // ANSI codes in pasted logs would fail the save
        handleKeyDown: (_view, e) => e.key === "Enter" && (e.ctrlKey || e.metaKey),
      },
      onUpdate({ editor: ed }) {
        const next: RichDoc = { v: 1, profile: live.current.profile, doc: cleanDoc(ed.getJSON()) as Record<string, unknown> };
        lastEmitted.current = next;
        live.current.onChange(next);
      },
    },
    [extensions],
  );

  /* Controlled value: only a value that is not the object we last emitted is pushed in (otherwise typing would
     reset the caret and StrictMode would loop). null clears the editor. */
  useEffect(() => {
    if (!editor || value === lastEmitted.current) return;
    lastEmitted.current = value;
    editor.commands.setContent((value?.doc as JSONContent | undefined) ?? EMPTY_DOC, { emitUpdate: false });
  }, [editor, value]);

  useImperativeHandle(ref, () => ({
    focus: (options) => {
      let dom: HTMLElement | null = null;
      try {
        dom = editor?.view.dom ?? null;
      } catch {
        dom = null; /* the view is not there yet */
      }
      if (!dom?.isConnected) return false;
      if (options?.scrollIntoView) dom.scrollIntoView(options.scrollIntoView);
      dom.focus();
      return true;
    },
  }), [editor]);

  function onFiles(e: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(e.target.files ?? []);
    e.target.value = "";
    if (editor && files.length > 0) editor.storage.uploads.start(files);
  }

  /* CL-369: an empty editor takes the template's sections; one with text keeps all of it and gets the sections after it. Nothing is ever replaced. */
  function insertTemplate(template: EditorTemplate) {
    if (!editor) return;
    insertedHints.current = { ...insertedHints.current, ...template.hints };
    const content = withTemplate((editor.getJSON().content ?? []) as Record<string, unknown>[], template, editor.isEmpty);
    editor.chain().focus().setContent({ type: "doc", content }, { emitUpdate: true }).run();
    onTemplate?.(template.key);
  }

  if (!editor) return null;
  const diagram = activeMermaidBlock(editor); // the preview shows the mermaid block the caret is in, and nothing otherwise
  return (
    <div className="rich-editor" data-profile={profile}>
      <Toolbar editor={editor} onAttach={attachments ? () => fileInput.current?.click() : undefined} templates={templates} onTemplate={insertTemplate} />
      <EditorContent editor={editor} />
      {/* keyed by the block: moving the caret to another block starts a clean preview, never the other block's picture */}
      {diagram ? <DiagramPreview key={diagram.pos} source={diagram.source} /> : null}
      {/* The hidden native file picker behind the Attach button; never visible, so no primitive applies. */}
      {attachments ? <input ref={fileInput} type="file" multiple hidden data-testid="editor-file-input" tabIndex={-1} aria-hidden="true" onChange={onFiles} /> : null}
    </div>
  );
}

export default RichTextEditor;
