/* The project's tab bar (CL-518): the SAME full-width bar as Settings (kit `menu-tabs`), its variant `menu-tabs-project`: the project's
   identity (mark, name; the lead is on Overview, CL-535) at the left, a separator, then Overview, Board, Reports ... that scroll sideways when the window is
   narrow. An archived project (CL-26) is in no list: its pages hand it in as `archived` (the project itself); the name then carries the
   "Archived" chip and the tabs are Board and List, the two views an archived project has. */
import { useEffect, useRef, type ReactNode } from "react";
import { useIntakeProject } from "../../intake/Directory";
import { intakePath } from "../../intake/navigation";
import { useEnabledPlugins } from "../../api/plugins";
import { PLUGIN_WEB } from "../../plugins/registry";
import { useMilestonesFeature } from "../../api/milestones";
import { useReleasesFeature } from "../../api/releases";
import { useProjectsAuthed } from "./queries";
import { Link } from "react-router-dom";
import type { ProjectOut } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Chip } from "../primitives";
import { MiniIcon } from "./icons";
import "./board.css";
import { ProjectMark } from "../ProjectMark";

export function ProjectTabs({ slug, search, current, archived: archivedProject = null, sub }: {
  /* CL-523: `sub` is the ticket page's slim second row (`.menu-tabs-sub`: the ticket's place and its actions); it joins the bar in one sticky header. */
  sub?: ReactNode;
  slug: string; search: string; current: "overview" | "board" | "reports" | "list" | "milestones" | "archive" | "releases" | "automations" | "scheduled" | "threads" | "intake" | `x/${string}`; archived?: ProjectOut | boolean | null;
}) {
  const { t } = useT();
  const projects = useProjectsAuthed();
  const archived = archivedProject !== null && archivedProject !== false;
  const project = typeof archivedProject === "object" && archivedProject !== null ? archivedProject : projects.data?.projects.find((p) => p.slug === slug);
  const open = project ? Object.entries(project.counts).reduce((n, [s, c]) => (s === "done" ? n : n + c), 0) : 0;
  const releases = useReleasesFeature(slug);
  const milestones = useMilestonesFeature(slug);
  const plugins = useEnabledPlugins(slug);
  const intakeProject = useIntakeProject(slug);
  const intake = Boolean(intakeProject);
  const intakeWaiting = intakeProject?.waiting ?? 0;
  const q = search ? `?${search}` : "";
  /* The tabs scroll sideways in a narrow window: the open one is brought into view when the page opens, and a soft fade (`data-more`) marks the side(s) with more to scroll. */
  const list = useRef<HTMLUListElement>(null);
  useEffect(() => {
    const box = list.current;
    if (!box) return;
    const el = box.querySelector<HTMLElement>('[aria-current="page"]');
    if (el) {
      const e = el.getBoundingClientRect();
      const b = box.getBoundingClientRect();
      if (e.right > b.right) box.scrollLeft += e.right - b.right + 40; /* clear of the fade */
      else if (e.left < b.left) box.scrollLeft -= b.left - e.left + 40;
    }
    const mark = () => {
      const start = box.scrollLeft > 1;
      const end = box.scrollLeft + box.clientWidth < box.scrollWidth - 1;
      if (start || end) box.dataset.more = start && end ? "both" : start ? "start" : "end";
      else delete box.dataset.more;
    };
    mark();
    box.addEventListener("scroll", mark, { passive: true });
    const ro = new ResizeObserver(mark);
    ro.observe(box);
    return () => { box.removeEventListener("scroll", mark); ro.disconnect(); };
  }, [current, project?.slug, archived, releases.enabled, milestones.enabled, plugins.length, intake]); /* a tab that appears later (a feature that is on) moves the open one */
  /* CL-525: the sticky header's whole height (both rows, which can wrap) goes to the page as `--menu-tabs-stack-h`, so the ticket's side column sticks below it. */
  const stack = useRef<HTMLDivElement>(null);
  const hasSub = Boolean(sub);
  useEffect(() => {
    const box = stack.current;
    const page = box?.parentElement;
    if (!box || !page) return;
    const set = () => page.style.setProperty("--menu-tabs-stack-h", `${box.offsetHeight}px`);
    set();
    const ro = new ResizeObserver(set);
    ro.observe(box);
    return () => { ro.disconnect(); page.style.removeProperty("--menu-tabs-stack-h"); };
  }, [hasSub]);
  const bar = (
    <nav className="menu-tabs menu-tabs-project" aria-label={t("board.views")}>
      {project ? (
        <div className="menu-tabs-id">
          <ProjectMark project={project} />
          <h1 className="menu-tabs-name" title={`${project.name} · ${t("board.summary", { open })}`}>{project.name}</h1>
          {archived ? <Chip>{t("projects.archived")}</Chip> : null}
        </div>
      ) : null}
      <ul className="menu-tabs-list" ref={list}>
      {/* Overview is the first tab; opening a project still lands on the Board. */}
      {archived ? null : (
        <li><Link className="menu-tab" to={`/p/${slug}/overview`} aria-current={current === "overview" ? "page" : undefined}>
          <MiniIcon name="overview" size="sm" />
          {t("board.tab.overview")}
        </Link></li>
      )}
      <li><Link className="menu-tab" to={`/p/${slug}${q}`} aria-current={current === "board" ? "page" : undefined}>
        <MiniIcon name="board" size="sm" />
        {t("board.tab.board")}
      </Link></li>
      {/* CL-969: only where the built-in Threads is on; beside the Board, as further on it falls off the screen at 1280. */}
      {!archived && plugins.some((p) => p.id === "threads") ? (
        <li><Link className="menu-tab" to={`/p/${slug}/threads`} aria-current={current === "threads" ? "page" : undefined}>
          <Icon name="message" size="sm" />
          {t("plugin.threads.page")}
        </Link></li>
      ) : null}
      {/* CL-498: right after the Board (the owner): the project's reports, for every live project. */}
      {archived ? null : (
        <li><Link className="menu-tab" to={`/p/${slug}/reports`} aria-current={current === "reports" ? "page" : undefined}>
          <MiniIcon name="report" size="sm" />
          {t("board.tab.reports")}
        </Link></li>
      )}
      <li><Link className="menu-tab" to={`/p/${slug}/list${q}`} aria-current={current === "list" ? "page" : undefined}>
        <MiniIcon name="list" size="sm" />
        {t("board.tab.list")}
      </Link></li>
      {/* Only where the project's `milestones` feature is on. */}
      {milestones.enabled && !archived ? (
        <li><Link className="menu-tab" to={`/p/${slug}/milestones`} aria-current={current === "milestones" ? "page" : undefined}>
          <MiniIcon name="milestone" size="sm" />
          {t("board.tab.milestones")}
        </Link></li>
      ) : null}
      {/* Filters are not carried into the Archive: its own filters live in its own query. */}
      {archived ? null : (
        <li><Link className="menu-tab" to={`/p/${slug}/archive`} aria-current={current === "archive" ? "page" : undefined}>
          <Icon name="inbox" size="sm" />
          {t("board.tab.archive")}
        </Link></li>
      )}
      {/* Only where the project's `releases` feature is on. */}
      {releases.enabled && !archived ? (
        <li><Link className="menu-tab" to={`/p/${slug}/releases`} aria-current={current === "releases" ? "page" : undefined}>
          <Icon name="tag" size="sm" />
          {t("board.tab.releases")}
        </Link></li>
      ) : null}
      {/* CL-312: the project's automations (stored and shown; the tab is there for every project). */}
      {archived ? null : (
        <li><Link className="menu-tab" to={`/p/${slug}/automations`} aria-current={current === "automations" ? "page" : undefined}>
          <Icon name="spark" size="sm" />
          {t("board.tab.automations")}
        </Link></li>
      )}
      {/* CL-497: the project's scheduled tasks (their own switch, default off; the tab is there for every project). */}
      {archived ? null : (
        <li><Link className="menu-tab" to={`/p/${slug}/scheduled`} aria-current={current === "scheduled" ? "page" : undefined}>
          <Icon name="clock" size="sm" />
          {t("board.tab.scheduled")}
        </Link></li>
      )}
      {!archived && intake && (
        <li><Link className="menu-tab" to={intakePath(slug)} aria-current={current === "intake" ? "page" : undefined}>
          <Icon name="inbox" size="sm" />
          {t("board.tab.intake")}
          {intakeWaiting > 0 && <span className="badge badge-accent" aria-label={t(intakeWaiting === 1 ? "intake.tab.waiting.one" : "intake.tab.waiting.other", { n: intakeWaiting })}>{intakeWaiting}</span>}
        </Link></li>
      )}
      {/* CL-259: a tab per project tab of every plugin that is ON for this project (its label is the plugin's own word). */}
      {archived
        ? null
        : plugins.flatMap((p) =>
            (PLUGIN_WEB[p.id]?.projectTabs ?? [])
              .filter((x) => p.contributes.projectTabs.includes(x.id))
              .map((x) => (
                <li key={`${p.id}/${x.id}`}><Link className="menu-tab" to={`/p/${slug}/x/${p.id}/${x.id}`} aria-current={current === `x/${p.id}/${x.id}` ? "page" : undefined}>
                  <Icon name={x.icon ?? "spark"} size="sm" />
                  {t(`plugin.${p.id}.${x.label}`)}
                </Link></li>
              )),
          )}
      </ul>
    </nav>
  );
  return sub ? <div className="menu-tabs-stack" ref={stack}>{bar}{sub}</div> : bar;
}
