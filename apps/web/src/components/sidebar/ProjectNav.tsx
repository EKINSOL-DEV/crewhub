/* The sidebar's project groups (CL-16): Favorites on top, then the rest, the Inbox last and fixed. Order and favourites
   are per person and live on the server (GET/PUT /api/me/sidebar). A row is a navigation link, the status dots (CL-117) and
   ONE ⋯ Menu (CL-133) that shows on hover or focus between the name and the dots (always on touch) and holds Favourite and
   Move up/down. Reordering: grab the row itself with a mouse, Alt+↑/↓ on a focused row, or the ⋯ menu (the keyboard and the
   phone). */
import {
  closestCenter, DndContext, MouseSensor, TouchSensor, useSensor, useSensors, type Announcements, type DragEndEvent,
} from "@dnd-kit/core";
import { arrayMove, SortableContext, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { NavLink, useNavigate } from "react-router-dom";
import { usePutSidebar, useSidebarPrefs } from "../../api/me";
import { useProjects } from "../../api/projects";
import type { ProjectOut } from "../../api/types";
import { useT } from "../../i18n";
import { buildLists, move, setFavorite, toItems, type Group, type SidebarLists } from "../../state/sidebarOrder";
import { Icon } from "../Icon";
import { Menu } from "../primitives";
import "./sidebar.css";
import { ProjectMark } from "../ProjectMark";
import { ProjectDots } from "./ProjectDots";
import { nameOrOff } from "../leadName";

interface RowApi {
  editable: boolean;
  /** A drag starts (`false`) or has ended (`true`): the click that ends it must not follow the link. */
  markDragged: (over: boolean) => void;
  onFavorite: (p: ProjectOut, on: boolean) => void;
  onMove: (group: Group, p: ProjectOut, by: number, focus: string[]) => void;
}

/* `drag` are the dnd-kit listeners: the link itself is the handle. A browser's own link drag and the long-press menu of a touch
   screen are switched off; the keyboard drags with Alt+↑/↓ and the ⋯ menu instead. */
function ProjectLink({ p, drag }: { p: ProjectOut; drag?: object }) {
  const { t } = useT();
  return (
    <NavLink
      className="nav-item"
      to={`/p/${p.slug}`}
      title={t("nav.projectLead", { lead: nameOrOff(t, p.lead.displayName, p.leadOff) })}
      draggable={false}
      onContextMenu={(e) => window.matchMedia?.("(pointer: coarse)").matches && e.preventDefault()}
      {...drag}
    >
      <ProjectMark project={p} />
      <span className="nav-text">{p.name}</span>
    </NavLink>
  );
}

function ProjectRow({ p, group, index, count, api }: { p: ProjectOut; group: Group; index: number; count: number; api: RowApi }) {
  const { t } = useT();
  const { listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: p.id, disabled: !api.editable, animateLayoutChanges: () => false }); // CL-250: no derived-transform animation after a drop (see the board card)
  const favorite = group === "favorites";
  const step = (by: number) => api.onMove(group, p, by, [".nav-actions .menu-wrap > button", ".nav-item"]);
  /* Alt+↑/↓ on the row's link, star or grip; keys inside the open menu keep their own meaning. */
  const onKeyDown = (e: KeyboardEvent<HTMLLIElement>) => {
    if (isDragging || !e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown") || (e.target as HTMLElement).closest(".menu")) return;
    e.preventDefault();
    api.onMove(group, p, e.key === "ArrowUp" ? -1 : 1, [`.nav-item`]);
  };
  return (
    <li
      ref={setNodeRef}
      className="nav-row"
      data-project-id={p.id}
      data-editable={api.editable ? "" : undefined}
      data-dragging={isDragging ? "" : undefined}
      style={{ transform: CSS.Translate.toString(transform ? { ...transform, x: 0 } : null), transition }}
      onKeyDown={onKeyDown}
    >
      <ProjectLink p={p} drag={api.editable ? listeners : undefined} />
      {!api.editable ? null : (
        <div className="nav-actions">
          <Menu
            trigger="more"
            name={t("nav.projectActions", { name: p.name })}
            className="nav-menu"
            iconSize="md"
            items={[
              { label: t(favorite ? "nav.removeFavorite" : "nav.addFavorite"), icon: <Icon name={favorite ? "star-filled" : "star"} />, onSelect: () => api.onFavorite(p, !favorite) },
              { separator: true },
              { label: t("nav.moveUp"), icon: <Icon name="arrow-up" />, onSelect: () => index > 0 && step(-1) },
              { label: t("nav.moveDown"), icon: <Icon name="arrow-down" />, onSelect: () => index < count - 1 && step(1) },
            ]}
          />
        </div>
      )}
      {/* After the actions in the tab order; the stylesheet puts the dots at the row's right edge. */}
      <ProjectDots p={p} />
    </li>
  );
}

const LONG_PRESS_MS = 450;
const MOVED_PX = 4; // the mouse's own activation distance: a drag that went less far than this did not move

function SortableList({ group, projects, api, onDrop }: { group: Group; projects: ProjectOut[]; api: RowApi; onDrop: (group: Group, from: number, to: number) => void }) {
  const { t } = useT();
  const navigate = useNavigate();
  /* A mouse drags after 4px; a finger after a long press (CL-141): 450 ms, so a slow tap is still a tap, and 8 px of tolerance, so a swipe
     still scrolls the drawer. The ⋯ menu moves rows too. */
  const sensors = useSensors(useSensor(MouseSensor, { activationConstraint: { distance: 4 } }), useSensor(TouchSensor, { activationConstraint: { delay: LONG_PRESS_MS, tolerance: 8 } }));
  const ids = projects.map((p) => p.id);
  const at = (id: unknown) => ids.indexOf(String(id));
  const name = (id: unknown) => projects[at(id)]?.name ?? "";
  const where = (id: unknown) => ({ name: name(id), pos: at(id) + 1, total: ids.length });
  const announcements: Announcements = {
    onDragStart: ({ active }) => t("nav.dnd.picked", { name: name(active.id) }),
    onDragOver: ({ active, over }) => (over ? t("nav.dnd.over", { ...where(active.id), pos: at(over.id) + 1 }) : undefined),
    onDragEnd: ({ active, over }) => (over ? t("nav.dnd.dropped", { ...where(active.id), pos: at(over.id) + 1 }) : undefined),
    onDragCancel: ({ active }) => t("nav.dnd.cancelled", { name: name(active.id) }),
  };
  const onDragEnd = ({ active, over, delta }: DragEndEvent) => {
    /* The click that ends a drag may land on the link it started on: swallow it, but only when the row really moved. A long press that
       ends without moving is an ordinary tap: the project opens and nothing is saved. */
    if (Math.hypot(delta.x, delta.y) > MOVED_PX) api.markDragged(true);
    else {
      /* dnd-kit itself stops the click that ends an activated drag, so the tap has to be done here. */
      const slug = projects[at(active.id)]?.slug;
      if (slug) navigate(`/p/${slug}`);
    }
    if (over && active.id !== over.id) onDrop(group, at(active.id), at(over.id));
  };
  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      accessibility={{ container: document.body, announcements }}
      onDragStart={() => api.markDragged(false)}
      onDragEnd={onDragEnd}
      onDragCancel={() => api.markDragged(true)}
    >
      <SortableContext items={ids} strategy={verticalListSortingStrategy}>
        {projects.map((p, i) => (
          <ProjectRow key={p.id} p={p} group={group} index={i} count={ids.length} api={api} />
        ))}
      </SortableContext>
    </DndContext>
  );
}

export function ProjectNav() {
  const { t } = useT();
  const projects = useProjects();
  const prefs = useSidebarPrefs();
  const save = usePutSidebar();
  const lists = useMemo(() => buildLists(projects.data?.projects ?? [], prefs.data?.items ?? []), [projects.data, prefs.data]);
  /* Nothing is editable, or even drawn, before the saved order is known: an early edit would overwrite it. If it cannot
     be loaded the projects still show in the default order, read-only. */
  const editable = projects.isSuccess && prefs.isSuccess;
  const show = projects.isSuccess && (prefs.isSuccess || prefs.isError);
  const dragged = useRef(false);
  const draggedTimer = useRef(0);
  /* Held for as long as a drag lasts, and a moment after it (the click ends the drag on the row it started on). */
  const markDragged = (over: boolean) => {
    dragged.current = true;
    window.clearTimeout(draggedTimer.current);
    if (over) draggedTimer.current = window.setTimeout(() => { dragged.current = false; }, 300);
  };
  /* dnd-kit stops the click that ends a drag but does not cancel it, so the browser would still follow the link under the pointer.
     This listener is registered before dnd-kit's own (which is added when a drag starts) and cancels it. */
  useEffect(() => {
    const cancel = (e: MouseEvent) => {
      if (!dragged.current || !(e.target as Element | null)?.closest?.(".nav-row > .nav-item")) return;
      e.preventDefault();
      dragged.current = false;
    };
    document.addEventListener("click", cancel, true);
    return () => document.removeEventListener("click", cancel, true);
  }, []);
  const [note, setNote] = useState("");
  const focus = useRef<{ id: string; selectors: string[] } | null>(null);
  
  /* A moved row is a moved DOM node and loses the focus: give it back to the same control (or the next that works). */
  useEffect(() => {
    const want = focus.current;
    if (!want) return;
    focus.current = null;
    const row = document.querySelector(`#sidebar [data-project-id="${want.id}"]`);
    for (const sel of want.selectors) {
      const el = row?.querySelector<HTMLElement>(sel);
      if (!el || (el as HTMLButtonElement).disabled) continue;
      el.focus();
      if (document.activeElement === el) return; // a control that is not drawn (the ⋯ of a row nobody hovers) cannot take it
    }
  }, [lists]);

  const commit = (next: SidebarLists) => editable && next !== lists && save({ items: toItems(next) });
  const announce = (next: SidebarLists, group: Group, p: ProjectOut) => {
    const list = next[group];
    setNote(t("nav.moved", { name: p.name, pos: list.findIndex((x) => x.id === p.id) + 1, total: list.length }));
  };
  const api: RowApi = {
    editable,
    markDragged,
    onFavorite: (p, on) => commit(setFavorite(lists, p.id, on)),
    onMove: (group, p, by, selectors) => {
      const next = move(lists, group, p.id, by);
      if (next === lists) return;
      focus.current = { id: p.id, selectors };
      announce(next, group, p);
      commit(next);
    },
  };
  const onDrop = (group: Group, from: number, to: number) => {
    const list = lists[group];
    if (!list[from]) return;
    commit({ ...lists, [group]: arrayMove(list, from, to) }); // dnd-kit's own live region announces the drop
  };

  if (!show) return null;
  return (
    <>
      {lists.favorites.length > 0 ? (
        <nav className="sidebar-section" aria-labelledby="favorites-label" data-testid="nav-favorites">
          <div className="sidebar-label">
            <span id="favorites-label">{t("nav.favorites")}</span>
          </div>
          <ul className="nav">
            <SortableList group="favorites" projects={lists.favorites} api={api} onDrop={onDrop} />
          </ul>
        </nav>
      ) : null}
      <nav className="sidebar-section" aria-labelledby="projects-label" data-testid="nav-projects">
        <div className="sidebar-label">
          <span id="projects-label">{t("nav.projects")}</span>
        </div>
        <ul className="nav">
          <SortableList group="others" projects={lists.others} api={api} onDrop={onDrop} />
          {lists.inbox ? (
            <li className="nav-row" data-project-id={lists.inbox.id} data-fixed="">
              <ProjectLink p={lists.inbox} />
              <ProjectDots p={lists.inbox} />
            </li>
          ) : null}
        </ul>
      </nav>
      <div className="sr-only" role="status" aria-live="polite">
        {note}
      </div>
    </>
  );
}
