/* The machine's check of a project's saved folders, one line each: the path, a check chip (fine, the problem in words, or "Not checked yet"),
   and how to ask the machine now (`crewhub doctor --report`, a copyable field, and the older command in a small line). Only what the server holds is listed: an edit that is not saved
   yet is not checked. Shown to admins. A member (403) and a project without folders show nothing; a read that FAILED (500, no network) says
   so with a way to try again, so it never looks like "no folders". */
import { CommandOnly } from "../../../mobile/flow";
import { useT } from "../../../i18n";
import { Icon } from "../../Icon";
import { Button, Card, Chip, Field } from "../../primitives";
import { useProjectFolders } from "../../../api/projects";
import { checkChip, folderReadSilent } from "./folderCheck";
import { Time } from "../../Time";

const DOCTOR = "crewhub doctor --report";

export function FolderChecks({ slug, id }: { slug: string; id: string }) {
  const { t } = useT();
  const q = useProjectFolders(slug);
  if (q.isError && !folderReadSilent(q.error))
    return (
      <Card variant="notice" state="attention" role="alert" data-testid="folder-checks-error">
        <Card.Body>
          <p className="notice-text"><span className="notice-title"><Icon name="alert" size="sm" />{t("project.folderCheck.loadError")}</span></p>
          <div className="notice-actions"><Button size="sm" onClick={() => void q.refetch()}>{t("wizard.lead.retry")}</Button></div>
        </Card.Body>
      </Card>
    );
  const folders = q.data?.folders ?? [];
  if (folders.length === 0) return null;
  return (
    <div className="wizard-group" data-testid="folder-checks" role="group" aria-labelledby={`${id}-title`}>
      <span className="label" id={`${id}-title`}>{t("project.folderCheck.title")}</span>
      <ul className="checklist-items">
        {folders.map((f) => {
          const { chip, key, item, icon } = checkChip(f);
          return (
            <li key={`${f.role}:${f.path}`} data-state={item}>
              <Icon name={icon} />
              <span>
                <span className="mono">{f.path}</span> <span className="hint">{t(`project.folderCheck.role.${f.role}`)}</span>{" "}
                <Chip.Check state={chip} meta={f.observedAt ? <Time iso={f.observedAt} kind="moment" /> : undefined}>{t(key)}</Chip.Check>
              </span>
            </li>
          );
        })}
      </ul>
      <CommandOnly><Field control="code" id={`${id}-doctor`} label={t("project.folderCheck.run")} value={DOCTOR} hint={<>{t("project.folderCheck.hint")}<br /><span className="subtle">{t("project.folderCheck.hintOld")}</span></>} /></CommandOnly>
    </div>
  );
}
