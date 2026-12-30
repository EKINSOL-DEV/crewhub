/* CL-963: on every page of an admin while a disk with crewhub's data is almost full: how much is left, what no longer works, what to do. The same kind of notice as
   DatabaseFileNotice, and under it: a file that is gone is more urgent. It goes away by itself. Primitives only. */
import { useDiskLow } from "../api/dashboard";
import { useT } from "../i18n";
import { useSession } from "../state/session";
import { Icon } from "./Icon";
import { Card } from "./primitives";
import { fmtSize } from "./ticket/format";

export function DiskLowNotice() {
  const { t } = useT();
  const { isAdmin } = useSession();
  const { data } = useDiskLow(isAdmin);
  if (!isAdmin || !data) return null;
  return (
    <div className="needs-login" data-testid="disk-low">
      <Card variant="notice" state="attention" role="alert">
        <Card.Body>
          <p className="notice-text">
            <span className="notice-title"><Icon name="alert" size="sm" />{t("diskLow.title", { free: fmtSize(data.free) })}</span>
            {data.uploadsRefused || data.noRoomForCopy ? <span className="notice-hint">{t(data.uploadsRefused ? "diskLow.uploads" : "diskLow.noCopy")}</span> : null}
            <span className="notice-hint">{t(data.database ? "diskLow.todo" : "diskLow.todoUploads")}</span>
          </p>
        </Card.Body>
      </Card>
    </div>
  );
}
