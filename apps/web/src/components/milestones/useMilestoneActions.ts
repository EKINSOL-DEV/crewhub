/* The actions on a row of the milestones list (edit, move up/down, done, cancel, reopen, archive, restore): one rule for the desktop page's row menu and the
   phone's row sheet. A stale revision (someone else changed the row) answers 409: the lists reload and the person tries again. */
import { useNavigate } from "react-router-dom";
import { ApiError } from "../../api/client";
import type { MilestoneSummary } from "../../api/types";
import { useT } from "../../i18n";
import type { MenuItem } from "../primitives";
import { useToast } from "../Toast";
import { canBecome, isOpen, milestonePagePath, moveAfter } from "./format";
import { useArchiveMilestone, useMoveMilestone, usePatchMilestone } from "../../api/milestones";

export function useMilestoneActions(slug: string, ids: string[]): (m: MilestoneSummary, index: number) => MenuItem[] {
  const { t } = useT();
  const navigate = useNavigate();
  const { toast, toastError } = useToast();
  const patch = usePatchMilestone(slug);
  const move = useMoveMilestone(slug);
  const archive = useArchiveMilestone(slug);
  const onError = (e: unknown) => (e instanceof ApiError && e.code === "version_conflict" ? toast(t("milestones.conflict")) : toastError(e));
  const setState = (m: MilestoneSummary, state: MilestoneSummary["state"]) => patch.mutate({ ref: m.id, revision: m.revision, state }, { onError });
  return (m, index) => {
    if (m.archivedAt) {
      return [{ label: t("milestones.action.restore"), onSelect: () => archive.mutate({ ref: m.id, revision: m.revision, restore: true }, { onError }) }];
    }
    const items: MenuItem[] = [{ label: t("milestones.action.edit"), onSelect: () => navigate(milestonePagePath(slug, m.key)) }];
    if (moveAfter(ids, index, "up") !== undefined) items.push({ label: t("milestones.action.moveUp"), onSelect: () => move.mutate({ ref: m.id, revision: m.revision, afterId: moveAfter(ids, index, "up") as string | null }, { onError }) });
    if (moveAfter(ids, index, "down") !== undefined) items.push({ label: t("milestones.action.moveDown"), onSelect: () => move.mutate({ ref: m.id, revision: m.revision, afterId: moveAfter(ids, index, "down") as string | null }, { onError }) });
    const sep: MenuItem[] = [];
    if (isOpen(m.state)) {
      sep.push({ label: t("milestones.action.done"), onSelect: () => setState(m, "done") });
      if (canBecome(m.state, "cancelled")) sep.push({ label: t("milestones.action.cancel"), onSelect: () => setState(m, "cancelled") });
    } else {
      sep.push({ label: t("milestones.action.reopen"), onSelect: () => setState(m, "active") });
      sep.push({ label: t("milestones.action.archive"), onSelect: () => archive.mutate({ ref: m.id, revision: m.revision }, { onError }) });
    }
    return sep.length ? [...items, { separator: true }, ...sep] : items;
  };
}
