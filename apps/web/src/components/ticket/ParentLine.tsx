/* On a subtask's page (CL-111 S4): the parent's key, title and status, under the breadcrumb. The parent is one more ticket read, so the
   line says its status as the parent's page does; while it loads or when it cannot be read, the key alone is the link. */
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import { useTicket } from "../../api/tickets";

export function ParentLine({ parentKey }: { parentKey: string }) {
  const { t } = useT();
  const q = useTicket(parentKey);
  const parent = q.data?.ticket;
  const status = parent ? (parent.status === "done" && parent.resolution === "rejected" ? t("resolution.rejected") : t(`status.${parent.status}`)) : undefined;
  return (
    <p className="parent-line" data-testid="parent-line">
      <span className="muted text-sm">{t("subtasks.parent.label")}</span>
      <Chip.Link type="ticket" to={`/t/${parentKey}`} linkKey={parentKey} title={parent?.title} state={status} hint={t("subtasks.parent.link", { key: parentKey })} />
    </p>
  );
}
