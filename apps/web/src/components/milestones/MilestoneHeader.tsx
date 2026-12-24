/* The milestone page's header (CL-37): title with its diamond and key, the state Menu, the owner Menu, the target date Field
   and the warning chips. A done or cancelled milestone is closed: only the state Menu (reopen) and the danger row work. */
import { useEffect, useState } from "react";
import { ApiError } from "../../api/client";
import type { Milestone, MilestoneCounts } from "../../api/types";
import { useProjectsAuthed } from "../board/queries";
import { usePrincipals } from "../../api/principals";
import { MilestoneIcon } from "../board/icons";
import { Avatar } from "../Avatar";
import { Icon } from "../Icon";
import { useT } from "../../i18n";
import { Button, Chip, Field, Menu, type MenuItem } from "../primitives";
import { useToast } from "../Toast";
import { HandoffSlot } from "./HandoffSlot";
import { canBecome, isOpen, isOverdue, STATES } from "./format";
import { OverdueChip } from "./MilestoneRow";
import { usePatchMilestone } from "../../api/milestones";
import { nameOrOff } from "../leadName";

/** A whole target date: YYYY-MM-DD, a real day, year 2000 or later (a date input reports "" while a part is missing). */
export const isWholeDate = (v: string): boolean => {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(v)) return false;
  const [y, mo, d] = v.split("-").map(Number);
  if (y < 2000) return false;
  const day = new Date(Date.UTC(y, mo - 1, d));
  return day.getUTCFullYear() === y && day.getUTCMonth() === mo - 1 && day.getUTCDate() === d;
};

export function MilestoneHeader({ milestone: m, counts, slug }: { milestone: Milestone; counts: MilestoneCounts; slug: string }) {
  const { t } = useT();
  const { toast, toastError } = useToast();
  const patch = usePatchMilestone(slug);
  const projects = useProjectsAuthed();
  const principals = usePrincipals();
  const [renaming, setRenaming] = useState(false);
  const [title, setTitle] = useState(m.title);
  const [error, setError] = useState<string | null>(null);
  const locked = !isOpen(m.state) || m.archivedAt !== null;
  /* The date is a local draft while it is typed (a browser fires onChange per keystroke of a date input): it is saved on blur or
     Enter, only when it is a whole date, and only when it changed. */
  const [date, setDate] = useState(m.targetDate ?? "");
  const [dateBad, setDateBad] = useState(false);
  useEffect(() => {
    if (!renaming) setTitle(m.title);
  }, [renaming, m.title]);
  useEffect(() => {
    setDate(m.targetDate ?? "");
    setDateBad(false);
  }, [m.targetDate]);

  const onError = (e: unknown) => {
    if (e instanceof ApiError && e.code === "version_conflict") toast(t("milestones.conflict"));
    else if (e instanceof ApiError && e.code === "validation_error" && (e.detail as { reason?: string } | null)?.reason === "not_owner") toast(t("milestones.owner.invalid"));
    else if (e instanceof ApiError && e.code === "validation_error" && (e.detail as { reason?: string } | null)?.reason === "owner_off") toast(t("milestones.owner.isOff"));
    else toastError(e);
  };
  const save = (changes: { title?: string; targetDate?: string | null; ownerId?: string | null; state?: Milestone["state"] }, then?: () => void) =>
    patch.mutate({ ref: m.id, revision: m.revision, ...changes }, { onSuccess: then, onError });

  const commitDate = () => {
    const next = date === "" ? null : date;
    if (next === (m.targetDate ?? null)) return setDateBad(false);
    if (next !== null && !isWholeDate(next)) return setDateBad(true);
    setDateBad(false);
    save({ targetDate: next });
  };

  const stateItems: MenuItem[] = STATES.filter((s) => canBecome(m.state, s)).map((s) => ({
    label: t(`milestone.state.${s}`),
    value: s,
    checked: s === m.state,
    icon: <MilestoneIcon state={s} />,
    onSelect: () => (s !== m.state ? save({ state: s }) : undefined),
  }));
  /* A person, or the project's lead agent: the server only takes a person or a lead agent. */
  const project = projects.data?.projects.find((p) => p.slug === slug);
  const lead = project?.leadOff ? undefined : project?.lead;
  const candidates = [
    ...(principals.data?.principals ?? []).filter((p) => p.kind === "user"),
    ...(lead ? [lead] : []),
    ...(m.owner ? [m.owner] : []),
  ].filter((p, i, all) => all.findIndex((q) => q.id === p.id) === i);
  const ownerItems: MenuItem[] = [
    { label: t("milestones.owner.none"), value: "", checked: m.owner === null, onSelect: () => (m.owner ? save({ ownerId: null }) : undefined) },
    ...candidates.map((p) => ({ label: p.id === m.owner?.id ? nameOrOff(t, p.displayName, m.ownerOff) : p.displayName, value: p.id, checked: p.id === m.owner?.id, onSelect: () => (p.id !== m.owner?.id ? save({ ownerId: p.id }) : undefined) })),
  ];
  const ownerName = m.owner ? nameOrOff(t, m.owner.displayName, m.ownerOff) : t("milestones.owner.none");
  const stateLabel = t(`milestone.state.${m.state}`);
  const overdue = isOverdue(m);
  const openTickets = m.state === "done" ? counts.scope - counts.completed : 0;
  return (
    <header className="milestone-header" data-testid="milestone-header">
      <div className="milestone-head-main">
        {renaming ? (
          <form
            className="milestone-rename"
            onSubmit={(e) => {
              e.preventDefault();
              const name = title.trim();
              if (!name) return setError(t("milestones.new.titleRequired"));
              if (name === m.title) return setRenaming(false);
              save({ title: name }, () => setRenaming(false));
            }}
          >
            <Field label={t("milestones.header.title")} value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} error={error ?? undefined} autoFocus />
            <Button type="submit" variant="primary" size="sm" disabled={patch.isPending}>
              {t("milestones.header.save")}
            </Button>
            <Button type="button" size="sm" onClick={() => setRenaming(false)}>
              {t("common.cancel")}
            </Button>
          </form>
        ) : (
          <h2 className="page-title milestone-title" data-testid="milestone-title">
            <MilestoneIcon state={m.state} size="lg" />
            <span className="row-id">{m.key}</span>
            <span>{m.title}</span>
            {!locked ? (
              <Button variant="ghost" size="sm" onClick={() => setRenaming(true)}>
                {t("milestones.header.rename")}
              </Button>
            ) : null}
          </h2>
        )}
        <div className="chip-row">
          <Menu
            trigger={{ variant: "chip", label: stateLabel, ariaLabel: t("milestones.header.setState", { state: stateLabel }), icon: <MilestoneIcon state={m.state} />, disabled: m.archivedAt !== null, data: { testid: "state-menu" } }}
            items={stateItems}
            name={t("milestones.header.state")}
            initialFocus="checked"
          />
          <Menu
            trigger={{
              variant: "chip",
              label: ownerName,
              ariaLabel: t("milestones.header.setOwner", { owner: ownerName }),
              icon: m.owner ? <Avatar kind={m.owner.kind} name={m.owner.displayName} size="xs" /> : undefined,
              disabled: locked,
              data: { testid: "owner-menu" },
            }}
            items={ownerItems}
            name={t("milestones.header.owner")}
            initialFocus="checked"
          />
          <Field
            size="sm"
            type="date"
            label={t("milestones.header.date")}
            hideLabel
            value={date}
            min="2000-01-01"
            disabled={locked}
            onChange={(e) => setDate(e.target.value)}
            onBlur={commitDate}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                commitDate();
              }
            }}
            error={dateBad ? t("milestones.header.dateHint") : undefined}
            data-testid="target-date"
          />
          {m.archivedAt ? <Chip>{t("milestones.archived")}</Chip> : null}
          {overdue && m.targetDate ? <OverdueChip date={m.targetDate} /> : null}
          {openTickets > 0 ? (
            <Chip tone="warn" icon={<Icon name="alert" size="sm" />}>
              {t(openTickets === 1 ? "milestones.openTickets.one" : "milestones.openTickets", { n: openTickets })}
            </Chip>
          ) : null}
        </div>
        {m.owner && m.ownerOff ? <p className="hint" data-testid="owner-off">{t("milestones.owner.off", { name: m.owner.displayName })}</p> : null}
      </div>
      <HandoffSlot />
    </header>
  );
}
