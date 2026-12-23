import { useContext, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import type { IntakeClient } from "../api/intake";
import type { IntakeFileOut } from "../api/types";
import { Button, Chip } from "../components/primitives";
import { useT } from "../i18n";
import { Text, WholeText } from "./Whole";

const NEW_TAB = { target: "_blank", rel: "noopener" }; // each is a download, also a picture; a refusal opens beside the page
const MAX_FILES = 10; // the server's limits: for one message, and for one file
const MAX_BYTES = 10 * 1024 * 1024;
const KINDS = "image/png,image/jpeg,image/gif,image/webp,.pdf,.txt,.md,.csv,.json,.log";
const PROBLEMS: Record<string, string> = {
  payload_too_large: "intake.files.tooLarge",
  unsupported_media_type: "intake.files.kind",
  validation_error: "intake.files.kind", // an empty file
  upload_full: "intake.files.full",
  upload_rate: "intake.files.rate",
  upload_busy: "intake.files.wait",
};

/** The files of one message. The server decides who gets the message, and with it the files. */
export function FileLinks({ files }: { files: IntakeFileOut[] }) {
  const { t } = useT();
  const whole = useContext(WholeText);
  if (!files.length) return null;
  return <div className="cluster" role="group" aria-label={t("intake.files")}>
    {files.map((file) => <Chip key={file.id} href={file.url} className={whole && file.filename.length > 30 ? "chip-wrap" : undefined} {...NEW_TAB}><Text>{file.filename}</Text></Chip>)}
  </div>;
}

/** Files for a message that is being written. An upload nobody sends is removed by the server later. */
export function useAttach(upload: IntakeClient["upload"], disabled: boolean): { ids: string[]; uploading: boolean; clear: () => void; control: ReactNode } {
  const { t } = useT();
  const picker = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<{ id: string; filename: string }[]>([]);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState("");
  const [refused, setRefused] = useState<{ name: string; why: string }[]>([]);
  const add = async (picked: File[]) => {
    setError(files.length + picked.length > MAX_FILES ? "intake.files.tooMany" : "");
    setUploading(true);
    const left: typeof refused = [];
    for (const file of picked.slice(0, MAX_FILES - files.length)) {
      if (file.size > MAX_BYTES) {
        left.push({ name: file.name, why: t("intake.files.tooLarge") });
        continue;
      }
      try {
        const sent = await upload(file);
        setFiles((held) => [...held, sent]);
      } catch (problem) {
        left.push({ name: file.name, why: problem instanceof ApiError && problem.code === "unavailable" ? problem.message : t((problem instanceof ApiError && PROBLEMS[problem.code]) || "intake.files.failed") });
      }
    }
    setRefused(left);
    setUploading(false);
  };
  return {
    ids: files.map((file) => file.id),
    uploading,
    clear: () => { setFiles([]); setError(""); setRefused([]); },
    control: <>
      {files.length > 0 && <div className="cluster">
        {files.map((file) => <Button key={file.id} size="sm" wrap disabled={disabled}
          onClick={() => setFiles((held) => held.filter((kept) => kept.id !== file.id))}>
          {t("intake.remove", { name: file.filename })}
        </Button>)}
      </div>}
      {(error || refused.length > 0) && <div role="alert" className="stack">
        {error && <Chip tone="warn" className="chip-wrap">{t(error)}</Chip>}
        {refused.map(({ name, why }, i) => <div key={i}><Chip tone="warn" className="chip-wrap">{t("intake.files.left", { name })}</Chip> {why}</div>)}
      </div>}
      <input ref={picker} type="file" multiple hidden accept={KINDS} aria-hidden="true" tabIndex={-1} data-testid="intake-files" onChange={(event) => {
        const picked = Array.from(event.target.files ?? []);
        event.target.value = "";
        if (picked.length) void add(picked);
      }} />
      <Button disabled={disabled || uploading || files.length >= MAX_FILES} onClick={() => picker.current?.click()}>
        {t(uploading ? "intake.files.busy" : "intake.files.add")}
      </Button>
    </>,
  };
}
