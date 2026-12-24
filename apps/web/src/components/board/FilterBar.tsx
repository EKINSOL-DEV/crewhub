/* Filter bar shared by the board and the list: text, assignee (avatar toggles), label, priority, kind. All values
   live in the URL (filters.ts); text is debounced so typing does not refetch on every key. */
import { useEffect, useRef, useState } from "react";
import { KINDS, PRIORITIES } from "../../api/types";
import { useT } from "../../i18n";
import { Avatar } from "../Avatar";
import { Button, Field, Menu, type MenuItem } from "../primitives";
import { assigneeOptions, EMPTY_FILTERS, hasFilters, RESOLUTION_FILTERS, STATE_FILTERS, SUBTASK_FILTERS, toggleValue, type TicketFilters } from "./filters";
import { Icon } from "../Icon";
import { MiniIcon } from "./icons";
import { useMilestoneOptions, useMilestonesEnabled } from "../../api/milestones";
import { useProjectsAuthed } from "./queries";
import { usePluginWords } from "../ticket/pluginStatus";
import { usePrincipals } from "../../api/principals";
import { useProjectLabels } from "../../api/labels";

const TEXT_DEBOUNCE_MS = 250;

interface Option {
  id?: string;
  value: string;
  label: string;
}

function FilterMenu({ name, icon, options, selected, onToggle, empty }: {
  name: string; icon: "tag" | "filter"; options: Option[]; selected: string[]; onToggle: (value: string) => void; empty?: string;
}) {
  const items: MenuItem[] = [
    ...(options.length === 0 && empty ? [{ group: empty }] : []),
    ...options.map((o) => ({ value: o.id ?? o.value, label: o.label, checked: selected.includes(o.value), onSelect: () => onToggle(o.value) })),
  ];
  return (
    <Menu trigger="filter" multiple name={name} icon={icon === "tag" ? <Icon name="tag" size="sm" /> : <MiniIcon name="filter" size="sm" />} count={selected.length} items={items} />
  );
}

/** The count line of the bar; nothing while the count is not known yet (`null`). */
function countLabel(t: (key: string, vars?: Record<string, string | number>) => string, count: number | null, more: boolean | undefined): string | null {
  if (count === null) return null;
  if (more) return t("filter.count.more", { n: count });
  return t(count === 1 ? "filter.count.one" : "filter.count.other", { n: count });
}

export function FilterBar({ slug, filters, onChange, count, more }: { slug: string; filters: TicketFilters; onChange: (f: TicketFilters) => void; /** null = not known yet (the first answer is on its way): no count is shown. */ count: number | null; more?: boolean }) {
  const { t } = useT();
  /* Only who has a ticket in this project (the project's `assigneeCounts`); a selected one stays so it can be cleared. */
  const counts = useProjectsAuthed().data?.projects.find((p) => p.slug === slug)?.assigneeCounts;
  const principals = assigneeOptions(usePrincipals().data?.principals ?? [], counts ?? {}, filters.assignee);
  const labels = useProjectLabels(slug, 60_000).data?.labels ?? [];
  const milestonesOn = useMilestonesEnabled(slug);
  /* Only when a plugin of this project brings words; one that is chosen stays, so it can be cleared. */
  const words = usePluginWords(slug);
  const wordOptions = [...words.map((w) => ({ value: w.id, label: w.title })), ...filters.pluginStatus.filter((id) => !words.some((w) => w.id === id)).map((id) => ({ value: id, label: id }))];
  const milestones = useMilestoneOptions(slug, milestonesOn).data ?? [];
  const [q, setQ] = useState(filters.q);
  const latest = useRef({ filters, onChange });
  latest.current = { filters, onChange };

  useEffect(() => setQ(filters.q), [filters.q]);
  useEffect(() => {
    if (q.trim() === latest.current.filters.q) return;
    const h = setTimeout(() => latest.current.onChange({ ...latest.current.filters, q }), TEXT_DEBOUNCE_MS);
    return () => clearTimeout(h);
  }, [q]);

  const toggle = (key: "assignee" | "label" | "priority" | "kind" | "state" | "milestone" | "resolution" | "pluginStatus") => (value: string) => onChange({ ...filters, [key]: toggleValue(filters[key], value) });
  return (
    <form className="filter-bar" role="search" aria-label={t("filter.label")} onSubmit={(e) => e.preventDefault()}>
      <Field
        className="field-search"
        id="filter-q"
        label={t("filter.text")}
        hideLabel
        size="sm"
        type="search"
        placeholder={t("filter.textPlaceholder")}
        value={q}
        onChange={(e) => setQ(e.target.value)}
      />
      <div className="filter-group" role="group" aria-label={t("filter.assignee")}>
        <span className="text-sm muted">{t("filter.assignee")}</span>
        <span className="cluster filter-avatars">
          {principals.map((p) => (
            <Button
              key={p.id}
              variant="avatar"
              pressed={filters.assignee.includes(p.id)}
              data-who={p.id}
              title={`${p.displayName} · ${p.count}`}
              icon={<Avatar kind={p.kind} name={p.displayName} />}
              onClick={() => toggle("assignee")(p.id)}
            >
              <span className="sr-only">{p.displayName}</span>
            </Button>
          ))}
          <Button
            variant="avatar"
            pressed={filters.assignee.includes("none")}
            data-who="none"
            title={t("filter.unassigned")}
            icon={<span className="avatar avatar-system avatar-sm" aria-hidden="true" />}
            onClick={() => toggle("assignee")("none")}
          >
            <span className="sr-only">{t("filter.unassigned")}</span>
          </Button>
        </span>
      </div>
      <div className="filter-group">
        <FilterMenu
          name={t("filter.labels")}
          icon="tag"
          options={[...new Map(labels.map((l) => [l.name, l])).values()].map((l) => ({ id: l.id, value: l.name, label: l.name }))}
          selected={filters.label}
          onToggle={toggle("label")}
          empty={t("filter.noLabels")}
        />
        <FilterMenu
          name={t("filter.priority")}
          icon="filter"
          options={PRIORITIES.map((p) => ({ value: p, label: t(`priority.${p}`) }))}
          selected={filters.priority}
          onToggle={toggle("priority")}
        />
        <FilterMenu
          name={t("filter.kind")}
          icon="filter"
          options={KINDS.map((k) => ({ value: k, label: t(`kind.${k}`) }))}
          selected={filters.kind}
          onToggle={toggle("kind")}
        />
        <FilterMenu
          name={t("watchdog.filter.state")}
          icon="filter"
          options={STATE_FILTERS.map((s) => ({ value: s, label: t(`watchdog.filter.state.${s}`) }))}
          selected={filters.state}
          onToggle={toggle("state")}
        />
        <FilterMenu
          name={t("filter.resolution")}
          icon="filter"
          options={RESOLUTION_FILTERS.map((r) => ({ value: r, label: t(`filter.resolution.${r}`) }))}
          selected={filters.resolution}
          onToggle={toggle("resolution")}
        />
        {/* One of: with the tickets, or only the subtasks; unticking both hides them (the default). */}
        <FilterMenu
          name={t("filter.subtasks")}
          icon="filter"
          options={SUBTASK_FILTERS.map((v) => ({ value: v, label: v === "only" ? t("filter.subtasks.only") : t("filter.subtasks.include") }))}
          selected={filters.subtasks ? [filters.subtasks] : []}
          onToggle={(v) => onChange({ ...filters, subtasks: filters.subtasks === v ? "" : (v as TicketFilters["subtasks"]) })}
        />
        {wordOptions.length > 0 ? (
          <FilterMenu name={t("filter.pluginStatus")} icon="filter" options={wordOptions} selected={filters.pluginStatus} onToggle={toggle("pluginStatus")} />
        ) : null}
        {milestonesOn ? (
          <FilterMenu
            name={t("filter.milestone")}
            icon="filter"
            options={[
              { value: "none", label: t("filter.noMilestone") },
              ...milestones.map((m) => ({ value: m.id, label: `${m.key} · ${m.title}` })),
            ]}
            selected={filters.milestone}
            onToggle={toggle("milestone")}
          />
        ) : null}
        {hasFilters(filters) ? (
          <Button variant="ghost" size="sm" onClick={() => onChange(EMPTY_FILTERS)}>
            {t("filter.clear")}
          </Button>
        ) : null}
      </div>
      <p className="filter-count" aria-live="polite">
        {countLabel(t, count, more)}
      </p>
    </form>
  );
}
