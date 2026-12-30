/* CL-964: on every page of an admin while the file of the database is gone and crewhub still has it open: do not restart, where the copy is, what to do
   with it. First of all notices, because a restart loses what is not in the copy. It goes away by itself. Primitives only. */
import { useDatabaseFile } from "../api/dashboard";
import { useT } from "../i18n";
import { formatAgo } from "../lib/time";
import { useSession } from "../state/session";
import { Icon } from "./Icon";
import { Card } from "./primitives";

/* Literal keys (no template), so the i18n key check sees each one. */
const TITLE = { gone: "databaseFile.gone", replaced: "databaseFile.replaced" } as const;
const FAILED = { full: "databaseFile.failed.full", failed: "databaseFile.failed.other" } as const;

export function DatabaseFileNotice() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { data } = useDatabaseFile(isAdmin);
  if (!isAdmin || !data) return null;
  const { folder, copiedAt } = data;
  return (
    <div className="needs-login" data-testid="database-file">
      <Card variant="notice" state="attention" role="alert">
        <Card.Body>
          <p className="notice-text">
            <span className="notice-title"><Icon name="alert" size="sm" />{t(TITLE[data.kind])}</span>
            <span className="notice-hint">{t("databaseFile.noRestart")}</span>
            {folder && copiedAt ? (
              <>
                <span className="notice-hint">{t(data.damaged ? "databaseFile.copyDamaged" : "databaseFile.copy", { ago: formatAgo(t, copiedAt, { kind: "age", sentence: true }), folder })}</span>
                {data.failed ? <span className="notice-hint">{t("databaseFile.noNewer")}</span> : null}
                {data.damaged ? null : <span className="notice-hint">{t("databaseFile.todo")}</span>}
              </>
            ) : <span className="notice-hint">{t(data.failed ? FAILED[data.failed] : "databaseFile.copying")}</span>}
          </p>
        </Card.Body>
      </Card>
    </div>
  );
}
