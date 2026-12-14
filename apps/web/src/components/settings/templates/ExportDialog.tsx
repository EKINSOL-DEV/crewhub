/* CL-377 S3: "Export" on a project type: the dialog reads the file the server would make, says what is in it (and what never is), and saves THAT content as a .json file.
   Admins only (the route refuses anyone else). The file's own text (names, labels) is shown as plain text. Primitives only: the card-dialog, Card, Button. */
import { useId } from "react";
import { useT } from "../../../i18n";
import type { ProjectTypeOut } from "../../../api/types";
import { useToast } from "../../Toast";
import { Button, Card, useCardDialog } from "../../primitives";
import { useExportFile } from "../../../api/projectTypes";

/** The file's name: from the pattern-checked id, never from text. */
export const exportFileName = (id: string) => `crewhub-type-${id}.json`;

function save(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

export function ExportDialog({ type, onClose }: { type: ProjectTypeOut; onClose: () => void }) {
  const { t } = useT();
  const { toast } = useToast();
  const titleId = useId();
  const file = useExportFile(type.id, true);
  const dialog = useCardDialog({ onClose });
  const data = file.data;
  const names = (data?.templates ?? []).map((x) => x.label);
  const skills = data?.types?.[0]?.skills ?? [];
  const download = () => {
    if (!data) return;
    const name = exportFileName(type.id);
    save(name, `${JSON.stringify(data, null, 2)}\n`);
    toast(t("types.export.done", { file: name }));
    onClose();
  };
  return (
    <dialog {...dialog} className="card-dialog" aria-labelledby={titleId} data-testid="export-dialog">
      <Card>
        <Card.Header title={t("types.export.title", { type: type.label })} titleId={titleId} />
        <Card.Body>
          <div className="stack">
            {file.isPending ? <p className="muted" role="status">{t("types.export.loading")}</p> : null}
            {file.isError ? <p role="alert">{t("types.export.failed")}</p> : null}
            {data ? (
              <>
                <p className="muted">{t("types.export.intro")}</p>
                <ul data-testid="export-contents">
                  <li>{t("types.export.type")}</li>
                  <li>{names.length > 0 ? t("types.export.templates", { n: names.length, list: names.join(", ") }) : t("types.export.noTemplates")}</li>
                  <li>{skills.length > 0 ? t("types.export.skills", { list: skills.join(", ") }) : t("types.export.noSkills")}</li>
                </ul>
                <p className="muted" data-testid="export-never">{t("types.export.never")}</p>
              </>
            ) : null}
          </div>
        </Card.Body>
        <Card.Footer>
          <div className="cluster">
            <Button variant="primary" disabled={!data} onClick={download} data-testid="export-download">{t("types.export.download")}</Button>
            <Button onClick={onClose}>{t("common.cancel")}</Button>
          </div>
        </Card.Footer>
      </Card>
    </dialog>
  );
}
