/* The app bar of a project page on a phone (CL-474 slice 6): the project's name and the section it shows ("Acme Press · Board") as ONE dropdown of every section
   (Overview, Board, List, Milestones, Archive, Releases, Automations and a plugin's tabs: the same list and the same feature switches as the desktop tabs), a
   second line with the open tickets and the lead, and the page's actions: the filter button and New ticket. Set with useAppBar, so it lives while the page does. */
import { useCallback, useMemo, type MouseEvent, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import type { ProjectOut } from "../api/types";
import { useProjectsAuthed } from "../components/board/queries";
import { MiniIcon } from "../components/board/icons";
import { useMilestonesFeature } from "../api/milestones";
import { Icon } from "../components/Icon";
import { Button, Menu, type MenuItem } from "../components/primitives";
import { useReleasesFeature } from "../api/releases";
import { useT } from "../i18n";
import { useIntakeProject } from "../intake/Directory";
import { intakePath } from "../intake/navigation";
import { useEnabledPlugins } from "../api/plugins";
import { PLUGIN_WEB } from "../plugins/registry";
import { useAppBar } from "./appbar";
import { nameOrOff } from "../components/leadName";

export type Section = "overview" | "board" | "reports" | "list" | "milestones" | "archive" | "releases" | "automations" | "scheduled" | "threads" | "intake" | `x/${string}`;

interface Tab {
  id: Section;
  to: string;
  label: string;
}

export function useProjectBar({ slug, current, archived, search, filtersOn = 0, onFilters, end, page }: {
  slug: string;
  current: Section;
  archived: ProjectOut | null;
  /** The URL's query (filters, sort), carried to the Board and the List but not elsewhere (as the desktop tabs do). */
  search: string;
  /** How many filters are on (the button says so). */
  filtersOn?: number;
  /** MUST be stable (a useCallback, a state setter): it goes into the bar's action, and a new one every render sets the bar every render, for ever.
      Absent: the page has no filters and the bar has no filter button. */
  onFilters?: (opener: HTMLElement) => void;
  /** The bar's last action instead of New ticket (a page's own + : New milestone). Must be stable (a useMemo'd node). */
  end?: ReactNode;
  /** The name of the one thing this page shows (a thread): it stands in the bar, and the project and the section in the small line under it. */
  page?: string;
}) {
  const { t } = useT();
  const navigate = useNavigate();
  const listed = useProjectsAuthed().data?.projects.find((p) => p.slug === slug);
  const project = archived ?? listed;
  const releases = useReleasesFeature(slug).enabled;
  const milestones = useMilestonesFeature(slug).enabled;
  const plugins = useEnabledPlugins(slug);
  const intake = useIntakeProject(slug);
  const q = search ? `?${search}` : "";
  const live = !archived;
  const tabs: Tab[] = [
    ...(live ? [{ id: "overview" as const, to: `/p/${slug}/overview`, label: t("board.tab.overview") }] : []),
    { id: "board", to: `/p/${slug}${q}`, label: t("board.tab.board") },
    ...(live && plugins.some((p) => p.id === "threads") ? [{ id: "threads" as const, to: `/p/${slug}/threads`, label: t("plugin.threads.page") }] : []),
    ...(live ? [{ id: "reports" as const, to: `/p/${slug}/reports`, label: t("board.tab.reports") }] : []),
    { id: "list", to: `/p/${slug}/list${q}`, label: t("board.tab.list") },
    ...(live && milestones ? [{ id: "milestones" as const, to: `/p/${slug}/milestones`, label: t("board.tab.milestones") }] : []),
    ...(live ? [{ id: "archive" as const, to: `/p/${slug}/archive`, label: t("board.tab.archive") }] : []),
    ...(live && releases ? [{ id: "releases" as const, to: `/p/${slug}/releases`, label: t("board.tab.releases") }] : []),
    ...(live ? [{ id: "automations" as const, to: `/p/${slug}/automations`, label: t("board.tab.automations") }] : []),
    ...(live ? [{ id: "scheduled" as const, to: `/p/${slug}/scheduled`, label: t("board.tab.scheduled") }] : []),
    ...(live && intake ? [{ id: "intake" as const, to: intakePath(slug), label: t("board.tab.intake") }] : []),
    ...(live
      ? plugins.flatMap((p) =>
          (PLUGIN_WEB[p.id]?.projectTabs ?? [])
            .filter((x) => p.contributes.projectTabs.includes(x.id))
            .map((x) => ({ id: `x/${p.id}/${x.id}` as const, to: `/p/${slug}/x/${p.id}/${x.id}`, label: t(`plugin.${p.id}.${x.label}`) })),
        )
      : []),
  ];
  const sig = tabs.map((x) => `${x.id}=${x.to}=${x.label}`).join("|");
  const items = useMemo<MenuItem[]>(
    () => tabs.map((x) => ({ label: x.label, checked: x.id === current, onSelect: () => void navigate(x.to) })),
    [sig, current, navigate], // eslint-disable-line react-hooks/exhaustive-deps -- `sig` is the tabs' value
  );
  const name = project?.name ?? slug;
  const section = tabs.find((x) => x.id === current)?.label ?? "";
  const open = project ? Object.entries(project.counts).reduce((n, [s, c]) => (s === "done" ? n : n + c), 0) : null;
  const sub = project && open !== null ? `${t("board.summary", { open })} · ${t("board.lead", { lead: nameOrOff(t, project.lead.displayName, project.leadOff) })}` : "";
  const place = section ? `${name} · ${section}` : name;
  const title = useMemo(
    () => (
      <>
        <Menu
          name={t("mobile.sections")}
          initialFocus="checked"
          trigger={{ variant: "ghost", size: "sm", label: <span className="appbar-name">{page ?? place}</span>, caret: true }}
          items={items}
        />
        {page || sub ? <small>{page ? place : sub}</small> : null}
      </>
    ),
    [t, page, place, items, sub],
  );
  const open_ = useCallback((e: MouseEvent<HTMLElement>) => onFilters?.(e.currentTarget), [onFilters]);
  const action = useMemo(
    () => (
      <>
        {onFilters ? <Button variant="ghost" size="sm" iconOnly pressed={filtersOn > 0} icon={<MiniIcon name="filter" />} aria-label={filtersOn ? t("mobile.filtersActive", { n: filtersOn }) : t("mobile.filters")} onClick={open_} /> : null}
        {end ?? (archived ? null : <Button variant="primary" size="sm" iconOnly to={`/new?project=${slug}`} icon={<Icon name="plus" />} aria-label={t("topbar.newTicket")} />)}
      </>
    ),
    [t, filtersOn, onFilters, open_, end, archived, slug],
  );
  useAppBar({ title, action });
}
