/* Attachments block: a plain list (upload arrives with the editor, T9b). Files open through the raw endpoint. A ticket without
   attachments draws nothing (CL-113: an empty block takes no room). */
import type { QueryKey } from "@tanstack/react-query";
import type { AttachmentOut } from "../../api/types";
import { useT } from "../../i18n";
import { formatDay } from "../../lib/time";
import { RemoveFile, type Home } from "./Removal";
import { fmtSize } from "./format";

/** `refresh`: what reads again after a file was removed. A file that outlived its comment says so (CL-966). */
export function FileList({ attachments, home, refresh }: { attachments: AttachmentOut[]; home: Home; refresh: QueryKey[] }) {
  const { t, lang } = useT();
  return (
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
          {a.deletedComment ? <p className="attachment-meta">{t("ticket.files.fromDeleted", { name: a.deletedComment.by, date: formatDay(a.deletedComment.at, { lang }) })}</p> : null}
          {a.canRemove ? <RemoveFile file={a} home={home} refresh={refresh} /> : null}
        </li>
      ))}
    </ul>
  );
}

export function AttachmentList({ attachments, home, refresh }: { attachments: AttachmentOut[]; home: Home; refresh: QueryKey[] }) {
  const { t } = useT();
  if (attachments.length === 0) return null;
  return (
    <section className="block" aria-labelledby="files-title">
      <div className="block-head">
        <h2 className="block-title" id="files-title">
          {t("ticket.files.title")} <span className="badge">{attachments.length}</span>
        </h2>
      </div>
      <FileList attachments={attachments} home={home} refresh={refresh} />
    </section>
  );
}
