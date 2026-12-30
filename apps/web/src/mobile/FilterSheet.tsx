/* The board's and the list's filters on a phone (CL-474 slice 6): the six filter buttons of the desktop bar, the assignee avatars and the text field become ONE
   CardSheet, a group per filter (each a set of checkboxes: ChoiceList with an array), the list's sort as one more group. Same filters, same URL
   as the desktop FilterBar. The text is a draft kept in the sheet and applied when it closes (typing must not refetch on every key). */
import { useState } from "react";
import { KINDS, PRIORITIES } from "../api/types";
import { useProjectsAuthed } from "../components/board/queries";
import { usePluginWords } from "../components/ticket/pluginStatus";
import { usePrincipals } from "../api/principals";
import { useProjectLabels } from "../api/labels";
import { assigneeOptions, EMPTY_FILTERS, hasFilters, RESOLUTION_FILTERS, STATE_FILTERS, SUBTASK_FILTERS, toggleValue, type TicketFilters } from "../components/board/filters";
import { useMilestoneOptions, useMilestonesEnabled } from "../api/milestones";
import { Button, Field } from "../components/primitives";
import { useT } from "../i18n";
import { CardSheet, ChoiceList, type Choice } from "./CardSheet";

export interface SortChoice {
  value: string;
  label: string;
}

export function FilterSheet({ slug, filters, onChange, onClose, opener, sort }: {
  slug: string;
  filters: TicketFilters;
  onChange: (f: TicketFilters) => void;
  onClose: () => void;
  opener: HTMLElement;
  /** The list only: how it can be sorted, what is chosen ("" = its own order) and what picking does. */
  sort?: { choices: readonly SortChoice[]; value: string; onPick: (v: string) => void };
}) {
  const { t } = useT();
  const counts = useProjectsAuthed().data?.projects.find((p) => p.slug === slug)?.assigneeCounts;
  const people = assigneeOptions(usePrincipals().data?.principals ?? [], counts ?? {}, filters.assignee);
  const labels = useProjectLabels(slug, 60_000).data?.labels ?? [];
  const milestonesOn = useMilestonesEnabled(slug);
  /* Only when a plugin of this project brings words; one that is chosen stays, so it can be cleared. */
  const words = usePluginWords(slug);
  const wordOptions = [...words.map((w) => ({ value: w.id, label: w.title })), ...filters.pluginStatus.filter((id) => !words.some((w) => w.id === id)).map((id) => ({ value: id, label: id }))];
  const milestones = useMilestoneOptions(slug, milestonesOn).data ?? [];
  const [q, setQ] = useState(filters.q);
  const done = () => {
    if (q.trim() !== filters.q) onChange({ ...filters, q });
    onClose();
  };
  const toggle = (key: "assignee" | "label" | "priority" | "kind" | "state" | "milestone" | "resolution" | "pluginStatus") => (v: string) => onChange({ ...filters, [key]: toggleValue(filters[key], v) });
  const group = (id: string, title: string, choices: readonly Choice[], value: readonly string[], onPick: (v: string) => void) =>
    choices.length === 0 ? null : (
      <section key={id} aria-labelledby={`fs-${id}`}>
        <h3 className="phone-filter-head" id={`fs-${id}`}>{title}</h3>
        <ChoiceList title={title} choices={choices} value={value} onPick={onPick} />
      </section>
    );
  return (
    <CardSheet
      title={t("mobile.filters")}
      onClose={done}
      opener={opener}
      footer={<>
        <Button disabled={!hasFilters(filters) && q === ""} onClick={() => { setQ(""); onChange(EMPTY_FILTERS); }}>{t("filter.clear")}</Button>
        <Button variant="primary" onClick={done}>{t("mobile.done")}</Button>
      </>}
    >
      <div className="phone-sheet-body">
        <form role="search" aria-label={t("filter.label")} onSubmit={(e) => { e.preventDefault(); done(); }}>
          <Field label={t("filter.text")} hideLabel id="fs-q" type="search" placeholder={t("filter.textPlaceholder")} value={q} onChange={(e) => setQ(e.target.value)} />
        </form>
        {sort ? (
          <section aria-labelledby="fs-sort">
            <h3 className="phone-filter-head" id="fs-sort">{t("mobile.sort")}</h3>
            <ChoiceList title={t("mobile.sort")} choices={sort.choices} value={sort.value} onPick={sort.onPick} />
          </section>
        ) : null}
        {group("assignee", t("filter.assignee"), [...people.map((p) => ({ value: p.id, label: p.displayName })), { value: "none", label: t("filter.unassigned") }], filters.assignee, toggle("assignee"))}
        {group("label", t("filter.labels"), [...new Map(labels.map((l) => [l.name, l])).values()].map((l) => ({ value: l.name, label: l.name })), filters.label, toggle("label"))}
        {group("priority", t("filter.priority"), PRIORITIES.map((p) => ({ value: p, label: t(`priority.${p}`) })), filters.priority, toggle("priority"))}
        {group("kind", t("filter.kind"), KINDS.map((k) => ({ value: k, label: t(`kind.${k}`) })), filters.kind, toggle("kind"))}
        {group("state", t("watchdog.filter.state"), STATE_FILTERS.map((s) => ({ value: s, label: t(`watchdog.filter.state.${s}`) })), filters.state, toggle("state"))}
        {group("resolution", t("filter.resolution"), RESOLUTION_FILTERS.map((r) => ({ value: r, label: t(`filter.resolution.${r}`) })), filters.resolution, toggle("resolution"))}
        {group("subtasks", t("filter.subtasks"), SUBTASK_FILTERS.map((v) => ({ value: v, label: v === "only" ? t("filter.subtasks.only") : t("filter.subtasks.include") })), filters.subtasks ? [filters.subtasks] : [], (v) => onChange({ ...filters, subtasks: filters.subtasks === v ? "" : (v as TicketFilters["subtasks"]) }))}
        {wordOptions.length > 0 ? group("pluginStatus", t("filter.pluginStatus"), wordOptions, filters.pluginStatus, toggle("pluginStatus")) : null}
        {milestonesOn ? group("milestone", t("filter.milestone"), [{ value: "none", label: t("filter.noMilestone") }, ...milestones.map((m) => ({ value: m.id, label: `${m.key} · ${m.title}` }))], filters.milestone, toggle("milestone")) : null}
      </div>
    </CardSheet>
  );
}
