/* The machine's check of a project's saved folders, one line each: the path, a check chip (fine, the problem in words, or "Not checked yet"),
   and how to ask the machine now. Only what the server holds is listed: an edit that is not saved
   yet is not checked. Shown to admins. A member (403) and a project without folders show nothing; a read that FAILED (500, no network) says
   so with a way to try again, so it never looks like "no folders". */
import { CommandOnly } from "../../../mobile/flow";
import { useT } from "../../../i18n";
import { Icon } from "../../Icon";
import { Button, Card, Chip, Field } from "../../primitives";
import { useProjectFolders } from "../../../api/projects";
import { useSession } from "../../../state/session";
import { checkChip, folderReadSilent } from "./folderCheck";
import { Time } from "../../Time";

export function FolderChecks({ slug, id, setup = false }: { slug: string; id: string; setup?: boolean }) {
  const { t } = useT();
  const { isDesktop } = useSession();
  const q = useProjectFolders(slug);
  if (q.isError && folderReadSilent(q.error)) return null;
  if (q.isError)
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
  const needsCheck = folders.some((f) => f.state !== "ok");
  const missing = folders.some((f) => f.state === "problem" && f.problem === "missing");
  const unchecked = folders.some((f) => f.state === "unchecked");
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
      {needsCheck ? (
        <div className="wizard-group">
          {/* The path is data from the project. Never interpolate it into a command. */}
          <p className="hint">{t(missing ? "project.folderCheck.create" : unchecked ? "project.folderCheck.unchecked" : "project.folderCheck.change")}</p>
          {setup ? <p className="hint">{t("project.folderCheck.later")}</p> : null}
          <CommandOnly>
            <Field control="code" id={`${id}-doctor`} label={t("project.folderCheck.run")} value={isDesktop ? "~/.local/bin/crewhub doctor --report" : "crewhub doctor --report"} hint={t("project.folderCheck.hint")} />
          </CommandOnly>
          <div className="cluster">
            {setup ? <Button size="sm" to={`/settings/projects/${slug}`} state={{ fromProjectSetup: true }}>{t("project.folderCheck.edit")}</Button> : null}
            <Button size="sm" disabled={q.isFetching} onClick={() => void q.refetch()}>{t("project.folderCheck.refresh")}</Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
