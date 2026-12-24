/** Erasing the words of a request and removing its files, for an admin of the project. Nothing brings it back, so what goes and what stays is said first. */
import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ApiError, api as http, intakeRefusal } from "../api/client";
import { intakeClient } from "../api/intake";
import type { IntakeFileOut, IntakeRequestOut, IntakeTriageOut } from "../api/types";
import { Button, Chip, Field } from "../components/primitives";
import { ConfirmRow, useConfirm } from "../components/settings/confirm";
import { Time } from "../components/Time";
import { useT } from "../i18n";
import { Text } from "./Whole";

/** In the place of words that were erased. */
export function ErasedText() {
  const { t } = useT();
  return <p className="muted">{t("intake.gone.title")}</p>;
}

/** Who took something out, and when. While a copy can still stand in the files of the server it does not say that it is gone. */
export function Gone({ gone }: { gone: IntakeRequestOut["gone"] }) {
  const { t } = useT();
  const { erased, files, traces, failed, stays } = gone;
  if (!erased && !files.length) return null;
  const line = (what: "text" | "file", by: string | null) => t(`intake.${traces ? "going" : "gone"}.${what}`, { name: by ?? t("intake.gone.person") });
  return <div className="intake-line" role="status">
    {erased && <span><strong>{line("text", erased.by)}</strong> · <Time iso={erased.at} /></span>}
    {files.map((file, i) => <span key={i}>{line("file", file.by)} · <Time iso={file.at} /></span>)}
    {traces && <p className="muted">{t(`intake.going.${failed ?? "traces"}`)}</p>}
    {stays.text && <p>{t("intake.stays.text")}</p>}
    {stays.files > 0 && <p>{t(stays.files === 1 ? "intake.stays.file.one" : "intake.stays.file.other", { count: stays.files })}</p>}
    {stays.name && <p>{t("intake.stays.name")}</p>}
    {(stays.text || stays.files > 0) && <p>{t("intake.stays.who")}</p>}
  </div>;
}

function RemoveFile({ file, busy, onYes }: { file: IntakeFileOut; busy: boolean; onYes: () => void }) {
  const { t } = useT();
  const confirm = useConfirm();
  return <div className="cluster">
    <Chip className="chip-wrap"><Text>{file.filename}</Text></Chip>
    {confirm.open ? <ConfirmRow confirm={confirm} question={t("intake.erase.fileAsk")} onConfirm={onYes} disabled={busy} />
      : <Button size="sm" ref={confirm.trigger} disabled={busy} aria-label={t("intake.erase.fileNamed", { name: file.filename })} onClick={confirm.ask}>{t("intake.erase.file")}</Button>}
  </div>;
}

/** Only an answer of the server says that nothing was erased. */
function problem(error: unknown): string {
  if (!(error instanceof ApiError) || error.status === 0) return "intake.erase.unsure";
  if (error.code === "version_conflict") return "intake.erase.changed";
  return error.status === 503 ? "intake.erase.waits" : error.status >= 500 ? "intake.erase.unsure" : "intake.erase.failed";
}

type Props = { at: IntakeTriageOut["erase"]; files: IntakeFileOut[]; ticket: string | null; erased: boolean; link?: boolean; narrow?: boolean };

/** `ticket`: the key of the ticket it became, which has a copy that stays. `erased`: every word that was read here is gone already. `narrow`: this reader does not see everything that goes. */
export function Erase({ at, ...rest }: Props) {
  return at && !(rest.erased && !at.files) ? <EraseForm at={at} {...rest} /> : null;
}

function EraseForm({ at, files, ticket, erased, link = true, narrow = false }: Props & { at: NonNullable<Props["at"]> }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const [also, setAlso] = useState(false);
  const confirm = useConfirm();
  const queries = useQueryClient();
  const work = useMutation({
    mutationFn: (fileId?: string) => {
      const client = intakeClient(at.projectId, (_, path, body) => http.post(path, body));
      return fileId ? client.removeFile(at.requestId, fileId, { revision: at.revision }) : client.erase(at.requestId, { revision: at.revision, files: also });
    },
    onSettled: () => {
      for (const key of ["intake", "intake-closed", "intake-navigation", "ticket"]) void queries.invalidateQueries({ queryKey: [key] });
    },
  });
  const run = (fileId?: string) => work.mutate(fileId, { onSuccess: () => { if (!fileId) setOpen(false); } });
  return <div className="stack">
    <div className="cluster"><Button size="sm" expanded={open} onClick={() => setOpen(!open)}>{t("intake.erase.open")}</Button></div>
    {open && <div className="intake-section">
      {files.length > 0 && <div className="stack">
        <h3>{t("intake.erase.files")}</h3>
        {files.map((file) => <RemoveFile key={file.id} file={file} busy={work.isPending} onYes={() => run(file.id)} />)}
      </div>}
      <h3>{t("intake.erase.text")}</h3>
      <p>{t("intake.erase.goes")}</p>
      {narrow && <p>{t("intake.erase.unseen")}</p>}
      <p>{t("intake.erase.stays")}</p>
      {ticket && <p><strong>{t("intake.erase.ticket", { key: ticket })}</strong>{link && <> <a href={`/t/${ticket}`}>{t("intake.erase.look", { key: ticket })}</a></>}</p>}
      {at.became.length > 0 && <p><strong>{t("intake.erase.became", { keys: at.became.join(", ") })}</strong></p>}
      {at.cameFrom && <p><strong>{t("intake.erase.cameFrom", { key: at.cameFrom })}</strong></p>}
      <p>{t("intake.erase.copies")}</p>
      {at.files > 0 && <Field control="checkbox" checked={also} disabled={work.isPending} label={t(at.files === 1 ? "intake.erase.also.one" : "intake.erase.also.other", { count: at.files })} onChange={(event) => setAlso(event.currentTarget.checked)} />}
      <div className="cluster">
        {confirm.open ? <ConfirmRow confirm={confirm} question={t("intake.erase.ask")} onConfirm={() => run()} disabled={work.isPending} />
          : <Button variant="danger" ref={confirm.trigger} disabled={work.isPending || (erased && !also)} onClick={confirm.ask}>{t("intake.erase.do")}</Button>}
      </div>
    </div>}
    {work.isError && <p role="alert">{intakeRefusal(work.error) ?? t(problem(work.error))}</p>}
  </div>;
}
