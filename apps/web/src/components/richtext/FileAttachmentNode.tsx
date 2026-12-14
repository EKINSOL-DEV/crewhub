/* `fileAttachment` (PLAN §2a): a block atom that points at an uploaded file. The client owns `attachmentId`; `name`,
   `size` and `mime` are shown from the upload response and rewritten by the server on save. */
import { mergeAttributes, Node, ReactNodeViewRenderer, NodeViewWrapper, type NodeViewProps } from "@tiptap/react";
import { useT } from "../../i18n";
import { fmtSize } from "../ticket/format";
import { Icon } from "../Icon";

function FileAttachmentView({ node, selected }: NodeViewProps) {
  const { t } = useT();
  const name = typeof node.attrs.name === "string" && node.attrs.name ? node.attrs.name : t("editor.file.unnamed");
  const size = Number(node.attrs.size);
  return (
    <NodeViewWrapper className="file-node" data-selected={selected ? "true" : undefined} data-testid="file-attachment" contentEditable={false}>
      <span className="chip">
        <Icon name="inbox" size="sm" />
        <span>{name}</span>
        {size > 0 ? <span className="file-size">· {fmtSize(size)}</span> : null}
      </span>
    </NodeViewWrapper>
  );
}

export const FileAttachmentNode = Node.create({
  name: "fileAttachment",
  group: "block",
  atom: true,
  selectable: true,
  draggable: true,
  addAttributes() {
    return {
      attachmentId: { default: null },
      name: { default: null },
      size: { default: null },
      mime: { default: null },
    };
  },
  parseHTML() {
    return [
      {
        tag: "div[data-file-attachment]",
        getAttrs: (el) => {
          const id = (el as HTMLElement).getAttribute("data-file-attachment") ?? "";
          return /^at_[0-9A-Z]{12}$/.test(id) ? { attachmentId: id, name: (el as HTMLElement).getAttribute("data-name") } : false;
        },
      },
    ];
  },
  renderHTML({ node, HTMLAttributes }) {
    return [
      "div",
      mergeAttributes(HTMLAttributes, {
        "data-file-attachment": node.attrs.attachmentId,
        "data-name": node.attrs.name ?? "",
      }),
    ];
  },
  addNodeView() {
    return ReactNodeViewRenderer(FileAttachmentView);
  },
});
