/* Attachments block: a plain list (upload arrives with the editor, T9b). Files open through the raw endpoint. A ticket without
   attachments draws nothing (CL-113: an empty block takes no room). */
import type { AttachmentOut } from "../../api/types";
import { useT } from "../../i18n";
import { fmtSize } from "./format";

export function AttachmentList({ attachments }: { attachments: AttachmentOut[] }) {
  const { t } = useT();
  if (attachments.length === 0) return null;
  return (
    <section className="block" aria-labelledby="files-title">
      <div className="block-head">
        <h2 className="block-title" id="files-title">
          {t("ticket.files.title")} <span className="badge">{attachments.length}</span>
        </h2>
      </div>
      <ul className="attachments">
        {attachments.map((a) => (
          <li key={a.id}>
            <a className="attachment" href={a.url} target="_blank" rel="noopener noreferrer">
              <span className="attachment-icon" aria-hidden="true">{(a.filename.split(".").pop() ?? "").slice(0, 3).toUpperCase()}</span>
              <span className="grow">
                <span className="attachment-name" style={{ display: "block" }}>{a.filename}</span>
                <span className="attachment-meta">{fmtSize(a.size)}</span>
              </span>
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}
