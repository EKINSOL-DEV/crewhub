/* Filters of the recent-activity card: project, type, who (people or agents) and "hide system". All values live in the
   dashboard URL (filters.ts). Menus are the Menu primitive with `multiple`; the system switch is a pressed Button. */
import { useT } from "../../i18n";
import { MiniIcon } from "../board/icons";
import { useProjectsAuthed } from "../board/queries";
import { Button, Menu, type MenuItem } from "../primitives";
import { ACTIVITY_TYPES, ACTOR_KINDS, EMPTY_ACTIVITY_FILTERS, hasActivityFilters, toggle, type ActivityFilters as Filters } from "./filters";

function FilterMenu({ name, options, selected, onToggle }: { name: string; options: { value: string; label: string }[]; selected: string[]; onToggle: (value: string) => void }) {
  const items: MenuItem[] = options.map((o) => ({ value: o.value, label: o.label, checked: selected.includes(o.value), onSelect: () => onToggle(o.value) }));
  return (
    <Menu trigger="filter" multiple name={name} icon={<MiniIcon name="filter" size="sm" />} count={selected.length} size="sm" items={items} />
  );
}

export function ActivityFilters({ filters, onChange }: { filters: Filters; onChange: (f: Filters) => void }) {
  const { t } = useT();
  const projects = useProjectsAuthed().data?.projects ?? [];
  const typeLabel = { created: t("activity.type.created"), comments: t("activity.type.comments"), status: t("activity.type.status"), reports: t("activity.type.reports") };
  const who = filters.actor.length + (filters.showSystem ? 1 : 0);
  const actorLabel = { user: t("activity.actor.user"), agent: t("activity.actor.agent") };
  return (
    <div className="feed-filters" role="group" aria-label={t("activity.filters")}>
      <FilterMenu
        name={t("activity.filter.project")}
        options={projects.map((p) => ({ value: p.slug, label: p.name }))}
        selected={filters.project}
        onToggle={(v) => onChange({ ...filters, project: toggle(filters.project, v) })}
      />
      <FilterMenu
        name={t("activity.filter.type")}
        options={ACTIVITY_TYPES.map((v) => ({ value: v, label: typeLabel[v] }))}
        selected={filters.type}
        onToggle={(v) => onChange({ ...filters, type: toggle(filters.type, v as (typeof ACTIVITY_TYPES)[number]) })}
      />
      <Menu
        trigger="filter"
        multiple
        name={t("activity.filter.actor")}
        icon={<MiniIcon name="filter" size="sm" />}
        count={who}
        size="sm"
        items={[
          ...ACTOR_KINDS.map((v) => ({ value: v, label: actorLabel[v], checked: filters.actor.includes(v), onSelect: () => onChange({ ...filters, actor: toggle(filters.actor, v) }) })),
          { separator: true },
          { value: "system", label: t("activity.filter.showSystem"), checked: filters.showSystem, onSelect: () => onChange({ ...filters, showSystem: !filters.showSystem }) },
        ]}
      />
      {hasActivityFilters(filters) ? (
        <Button variant="ghost" size="sm" onClick={() => onChange(EMPTY_ACTIVITY_FILTERS)}>
          {t("filter.clear")}
        </Button>
      ) : null}
    </div>
  );
}
