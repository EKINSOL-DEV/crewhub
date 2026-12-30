/* The quick-action menu of a ticket card or list row (CL-20): the Menu primitive's context variant, filled from the shared
   actions module. Rows that would change nothing are left out. */
import { PRIORITIES } from "../../api/types";
import { useProjects } from "../../api/projects";
import { useProjectLabels } from "../../api/labels";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon, type IconName } from "../Icon";
import { kitPriority, kitStatus, Menu, type MenuItem } from "../primitives";
import { useArchiveActions } from "../board/queries";
import { availableActions, isReservedLabel, useTicketActions, type ActionTarget } from "./actions";
import { statusChoices, usePluginWords } from "./pluginStatus";

/* `onReject` opens the reason dialog (the caller mounts it: this menu unmounts when it closes). Only a person rejects. */
export function TicketContextMenu({ target, at, onClose, onReject }: { target: ActionTarget; at: { x: number; y: number } | null; onClose: (refocus: boolean) => void; onReject?: (target: ActionTarget) => void }) {
  const { t } = useT();
  const actions = useTicketActions();
  const archiveActions = useArchiveActions();
  const { principal } = useSession();
  const projects = useProjects(false);
  const lead = projects.data?.projects.find((p) => p.slug === target.slug)?.lead ?? null;
  const can = availableActions(target, principal?.id, lead);
  const labels = useProjectLabels(target.slug, 60_000);
  const applied = new Set((target.labels ?? []).map((l) => l.id));
  const offered = (labels.data?.labels ?? []).filter((l) => !isReservedLabel(l.name));
  const rejected = target.status === "done" && target.resolution === "rejected";
  const choices = statusChoices(t, target, usePluginWords(target.slug));

  const people: MenuItem[] = [];
  if (can.assignToMe) people.push({ label: t("actions.assignToMe"), onSelect: () => void actions.assignToMe(target) });
  if (can.assignToLead && lead) people.push({ label: t("actions.assignToLead", { lead: lead.displayName }), onSelect: () => void actions.assignToLead(target) });
  if (can.unassign) people.push({ label: t("actions.unassign"), onSelect: () => void actions.unassign(target) });
  if (can.waitOnMe) people.push({ label: t("actions.waitOnMe"), onSelect: () => void actions.waitOnMe(target) });
  if (can.clearWaiting) people.push({ label: t("actions.clearWaiting"), onSelect: () => void actions.clearWaiting(target) });

  const items: MenuItem[] = [
    ...people,
    ...(people.length ? [{ separator: true } as const] : []),
    {
      label: t("actions.moveTo"),
      submenu: [
        ...choices.map((c) => ({
          value: c.value,
          label: c.text,
          checked: c.checked,
          icon: <Icon name={`st-${kitStatus(c.status)}` as IconName} className="status-icon" />,
          onSelect: () => !c.checked && void actions.setStatus(target, c.status, c.word),
        })),
        /* Done, closed as won't do: asks for the reason first (CL-89). */
        ...(onReject && principal?.kind === "user"
          ? [{
              value: "rejected",
              label: t("actions.rejectItem"),
              checked: rejected,
              icon: <Icon name="x" className="status-icon" />,
              onSelect: () => !rejected && onReject(target),
            }]
          : []),
      ],
    },
    {
      label: t("actions.priority"),
      submenu: PRIORITIES.map((p) => ({
        value: p,
        label: t(`priority.${p}`),
        checked: target.priority === p,
        icon: <Icon name={`pr-${kitPriority(p)}` as IconName} />,
        onSelect: () => target.priority !== p && void actions.setPriority(target, p),
      })),
    },
    ...(offered.length
      ? [
          {
            label: t("actions.labels"),
            submenu: offered.map((l) => ({
              value: l.id,
              label: l.name,
              checked: applied.has(l.id),
              keepOpen: true,
              onSelect: () => actions.toggleLabel(target, l, !applied.has(l.id)),
            })),
          },
        ]
      : []),
    { separator: true },
    /* Only a Done ticket can be archived (the Done column and the List show unarchived tickets only). */
    ...(target.status === "done" && principal?.kind === "user"
      ? [{ label: t("archive.archive"), onSelect: () => archiveActions.archive({ id: target.id, key: target.key, slug: target.slug, version: target.version }) }, { separator: true } as const]
      : []),
    { label: t("actions.copyLink"), onSelect: () => void actions.copyLink(target) },
    { label: t("actions.openNewTab"), onSelect: () => actions.openInNewTab(target) },
  ];
  const form = {
    label: t("actions.commentLabel"),
    placeholder: t("actions.commentPlaceholder"),
    submitLabel: t("actions.commentSend"),
    onSubmit: (text: string) => actions.quickComment(target, text),
  };
  return <Menu trigger="context" at={at} onClose={onClose} items={items} form={form} name={t("actions.menu", { key: target.key })} />;
}
