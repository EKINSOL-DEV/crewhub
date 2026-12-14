/* The preview of the builder (CL-312 S3 on S2, contract section 13): what the draft WOULD have done on the project's recent history. It writes nothing. A skipped action and a
   stopped automation are shown word for word as the server says them. */
import type { PreviewOut } from "../../../api/types";
import { Button, Card, Chip } from "../../primitives";
import { useT } from "../../../i18n";

export function PreviewPanel({ preview, pending, failed, canTry, onTry }: { preview: PreviewOut | null; pending: boolean; failed: boolean; canTry: boolean; onTry: () => void }) {
  const { t } = useT();
  return (
    <Card as="section" aria-label={t("automations.preview.title")} data-testid="automation-preview">
      <Card.Header title={t("automations.preview.title")} />
      <Card.Body>
        <div className="preview-actions">
          <Button onClick={onTry} disabled={!canTry || pending} data-testid="preview-try">{preview ? t("automations.preview.again") : t("automations.preview.try")}</Button>
          {preview?.ok ? <Chip>{t("automations.preview.nothingChanged")}</Chip> : null}
        </div>
        {failed ? <p role="alert">{t("automations.preview.failed")}</p> : null}
        {preview?.ok ? (
          <>
            <p className="subtle">{t("automations.preview.counts", preview.counts)} · {t("automations.preview.window", { n: preview.window.events })}</p>
            {!preview.projectEnabled ? <p className="subtle">{t("automations.preview.off")}</p> : null}
            {preview.entries.length === 0 ? <p className="subtle">{t("automations.preview.empty")}</p> : (
              <table className="table preview-table" aria-label={t("automations.preview.title")}>
                <thead><tr><th>{t("automations.preview.col.ticket")}</th><th>{t("automations.preview.col.what")}</th><th>{t("automations.preview.col.result")}</th></tr></thead>
                <tbody>
                  {preview.entries.map((e) => (
                    <tr key={`${e.ticket.key}:${e.event.seq}`} data-result={e.result}>
                      <td><span className="mono">{e.ticket.key}</span> {e.ticket.title}</td>
                      <td>
                        {e.result === "would_act" ? (
                          <ul className="preview-actions-list">
                            {e.actions.map((a, i) => <li key={i} data-verdict={a.verdict}>{a.verdict === "skipped" ? `${a.text} · ${t("automations.preview.skipped", { reason: a.reason ?? "" })}` : a.text}</li>)}
                          </ul>
                        ) : <span className="subtle">{e.reason ?? ""}</span>}
                        {e.others.length > 0 ? <p className="subtle">{t("automations.preview.others", { names: e.others.map((o) => o.name).join(", ") })}</p> : null}
                      </td>
                      <td><Chip>{t(`automations.preview.result.${e.result}`)}</Chip></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {preview.window.cut && preview.window.scanned ? <p className="subtle" data-testid="preview-cut">{t("automations.preview.cut", { n: preview.window.scanned })}</p> : null}
            <p className="subtle" data-testid="preview-note">{t("automations.preview.note")}</p>
          </>
        ) : preview && !preview.ok ? preview.errors.map((e) => <p key={e.path + e.code} className="err-line" role="alert">{e.message}</p>) : null}
      </Card.Body>
    </Card>
  );
}
