/* The five-column board with drag and drop (@dnd-kit core + sortable). Pointer, touch (long press) and keyboard
   (Space lifts, arrows move, Space drops; Alt + arrows moves a focused card at once). The dragged layout lives in
   local state until the drop; the drop calls `onMove`, whose optimistic cache update takes over.
   `readOnly` (an archived project, or a project that is not known to be active yet): the same columns and cards, the
   arrow keys still select and Enter still opens, but nothing moves and nothing is created: no sensors, no "add a ticket"
   buttons, no Done menu, no quick-action menu. */
import {
  closestCenter, DndContext, DragOverlay, getFirstCollision, KeyboardSensor, MouseSensor, pointerWithin, rectIntersection, TouchSensor,
  useDroppable, useSensor, useSensors, type Announcements, type CollisionDetection, type DragOverEvent, type UniqueIdentifier,
} from "@dnd-kit/core";
import { arrayMove, SortableContext, sortableKeyboardCoordinates, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { ApiError } from "../../api/client";
import type { ArchivePreviewResponse, BoardColumn, Status, TicketCard } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button, Card, Chip, Menu, type MenuItem } from "../primitives";
import { allReleases, releasePagePath, releasesPath } from "../releases/format";
import { useReleases, useReleasesFeature } from "../../api/releases";
import { ConfirmRow, useConfirm } from "../settings/confirm";
import { useToast } from "../Toast";
import { columnOfCard, columnOrder, idsByStatus, keyboardPlacement, READY, statusOfColumn, type ColumnId } from "./board-ops";
import { SPRING_MS, useColumnFolds } from "./columns";
import { DeployPanel, ReadyHeader } from "../deploy/DeployColumn";
import { isArrow, neighbour } from "./keynav";
import { fetchArchivePreview, useArchiveDone } from "../../api/archive";
import { liftAsked } from "./questions";
import { CardContent, cardStateAttrs, SortableCard } from "./TicketCard";
import "./archive.css";
import "./board.css";

const COL = "col:";
type Ids = Record<string, string[]>;
const statusOfDroppable = (id: UniqueIdentifier) => (String(id).startsWith(COL) ? (String(id).slice(COL.length) as ColumnId) : null);
const containerOf = (ids: Ids, id: UniqueIdentifier): ColumnId | undefined => statusOfDroppable(id) ?? (Object.keys(ids).find((s) => ids[s].includes(String(id))) as ColumnId | undefined);
type Translate = (key: string, vars?: Record<string, string | number>) => string;
/* A column's name: a status, or the ready-for-deploy column (CL-128). */
const columnLabel = (t: Translate, id: ColumnId) => (id === READY ? t("board.ready.title") : t(`status.${id}`));

export interface MoveRequest {
  id: string;
  key: string;
  /** The column the card was dropped in: a status, or the ready-for-deploy column. */
  status: ColumnId;
  afterId: string | null;
  version: number;
}

interface Props {
  slug: string;
  columns: BoardColumn[];
  meId: string | undefined;
  filtered: boolean;
  onMove: (m: MoveRequest) => void;
  readOnly?: boolean;
  /** The first answer is still on its way: an empty column says "Loading…", not that the project has no tickets. */
  loading?: boolean;
  /** CL-719: the subtasks in Review could not be loaded: the Review column says so, with "Try again". */
  subtasksFailed?: boolean;
  onRetrySubtasks?: () => void;
}


/* "Archive all done…" (CL-21): previews every done ticket of the project (the board's filters and its 30-day window do not
   apply), asks once with the counts of that preview, then posts the previewed snapshot. A `snapshot_stale` answer previews
   again and asks again with the new counts. */
function useArchiveAll(slug: string) {
  const { t } = useT();
  const qc = useQueryClient();
  const { toast, toastError } = useToast();
  const confirm = useConfirm();
  const post = useArchiveDone(slug);
  const [preview, setPreview] = useState<ArchivePreviewResponse | null>(null);
  const [busy, setBusy] = useState(false);

  const ask = async () => {
    setBusy(true);
    try {
      const next = await fetchArchivePreview(qc, slug);
      if (next.count === 0) {
        setPreview(null);
        confirm.close();
        toast(t("archive.all.none"), t("archive.all.noneText"));
      } else {
        setPreview(next);
        confirm.ask();
      }
    } catch (e) {
      toastError(e);
    } finally {
      setBusy(false);
    }
  };
  const cancel = () => {
    setPreview(null);
    confirm.close();
  };
  const run = () => {
    if (!preview) return;
    post.mutate(
      { tickets: preview.tickets.map((k) => ({ id: k.id, version: k.version })) },
      {
        onSuccess: ({ archived }) => {
          setPreview(null);
          toast(t("archive.all.done", { n: archived }), undefined, { label: t("archive.all.view"), to: `/p/${slug}/archive` });
        },
        onError: (e) => {
          if (e instanceof ApiError && e.code === "snapshot_stale") {
            toast(t("archive.all.stale"), t("archive.all.staleText"));
            void ask();
          } else {
            setPreview(null);
            toastError(e);
          }
        },
      },
    );
  };
  const question = preview
    ? [preview.count === 1 ? t("archive.all.askOne") : t("archive.all.ask", { n: preview.count }), preview.olderCount > 0 ? t("archive.all.older", { n: preview.olderCount }) : ""].filter(Boolean).join(" ")
    : "";
  return { confirm, preview, busy: busy || post.isPending, ask, cancel, run, question };
}

/* The Done column's header: the column's own parts plus the "Archive all done…" menu. While the confirmation is open it
   replaces them; the heading stays mounted (hidden from sight) so the column keeps its accessible name. The focus goes
   back to the menu button whenever the confirmation closes. */
function DoneHeader({ slug, label, count, foldItems }: { slug: string; label: string; count: number; foldItems: MenuItem[] }) {
  const { t } = useT();
  const navigate = useNavigate();
  const archiveAll = useArchiveAll(slug);
  /* "Make release…" opens the form on the Releases tab (full width, not in the column); with a draft open it becomes "Open draft release". */
  const feature = useReleasesFeature(slug);
  const draft = allReleases(useReleases(slug, feature.enabled).data).find((r) => r.state === "draft" && !r.deletedAt);
  const asking = archiveAll.confirm.open && archiveAll.preview !== null;
  const header = useRef<HTMLElement>(null);
  const wasAsking = useRef(false);
  useEffect(() => {
    if (wasAsking.current && !asking) header.current?.querySelector<HTMLElement>(".menu-wrap > button")?.focus();
    wasAsking.current = asking;
  }, [asking]);
  return (
    <header className="column-header" ref={header}>
      {asking ? <ConfirmRow confirm={archiveAll.confirm} question={archiveAll.question} onConfirm={archiveAll.run} disabled={archiveAll.busy} /> : <Chip.Status value="done" iconOnly decorative />}
      <h2 id="col-done" className={asking ? "column-title sr-only" : "column-title"} tabIndex={-1}>
        {label}
      </h2>
      {asking ? null : (
        <>
          <span className="badge" aria-label={t("board.columnLabel", { status: label, count })}>
            {count}
          </span>
          <Menu
            trigger="more"
            name={t("archive.doneMenu")}
            disabled={archiveAll.busy}
            items={[
              { label: t("archive.all"), onSelect: () => void archiveAll.ask() },
              ...(feature.enabled
                ? [draft ? { label: t("releases.openDraft"), onSelect: () => navigate(releasePagePath(slug, draft.id)) } : { label: t("releases.make"), onSelect: () => navigate(`${releasesPath(slug)}?make=1`) }]
                : []),
              { separator: true },
              ...foldItems,
            ]}
          />
          <NewButton slug={slug} status="done" label={label} />
        </>
      )}
    </header>
  );
}

function NewButton({ slug, status, label }: { slug: string; status: Status; label: string }) {
  const { t } = useT();
  return (
    <Button
      variant="ghost"
      size="sm"
      iconOnly
      to={`/new?project=${encodeURIComponent(slug)}&status=${status}`}
      icon={<Icon name="plus" size="sm" />}
      aria-label={t("board.newIn", { status: label })}
    />
  );
}

/* The column's three-dots menu (CL-129): fold it, fold the others, bring them all back. The Done column adds these to its own menu. */
function foldMenu(t: Translate, status: ColumnId, folds: FoldActions, order: readonly ColumnId[]): MenuItem[] {
  const others = order.filter((x) => x !== status && !folds.collapsed.has(x)).length;
  return [
    { label: t("board.col.collapse"), onSelect: () => folds.fold(status) },
    ...(others > 0 ? [{ label: t("board.col.collapseOthers"), onSelect: () => folds.foldOthers(status) }] : []),
    ...(folds.collapsed.size > 0 ? [{ separator: true } as const, { label: t("board.col.expandAll"), onSelect: folds.unfoldAll }] : []),
  ];
}

interface FoldActions {
  collapsed: ReadonlySet<ColumnId>;
  fold: (s: ColumnId) => void;
  foldOthers: (s: ColumnId) => void;
  unfold: (s: ColumnId) => void;
  unfoldAll: () => void;
}

/* A folded column (CL-129): a strip with the status icon, the count, a dot when a ticket waits on you and the name set sideways. One
   button expands it; the whole strip is a drop target (a card dropped on it lands at the top of the column). */
function CollapsedColumn({ status, count, waiting, target, onExpand }: { status: ColumnId; count: number; waiting: number; target: boolean; onExpand: () => void }) {
  const { t } = useT();
  const { setNodeRef } = useDroppable({ id: COL + status });
  const label = columnLabel(t, status);
  const name = [count === 1 ? t("board.strip.expandOne", { status: label }) : t("board.strip.expand", { status: label, count }), waiting > 0 ? t("board.strip.waiting", { n: waiting }) : ""].filter(Boolean).join(", ");
  return (
    <Card as="section" variant="column-collapsed" ref={setNodeRef} className={target ? "is-over" : undefined} data-status={status} aria-label={t("board.strip.label", { status: label })}>
      <Button
        variant="strip"
        data-strip={status}
        expanded={false}
        aria-label={name}
        onClick={onExpand}
        icon={
          <>
            <Icon name="panel-open" size="sm" />
            <Chip.Status value={statusOfColumn(status)} iconOnly decorative />
            <span className="badge" aria-hidden="true">{count}</span>
            {waiting > 0 ? <span className="dot" aria-hidden="true" title={t("board.strip.waiting", { n: waiting })} /> : null}
            <span className="column-strip-name" aria-hidden="true">{label}</span>
          </>
        }
      />
    </Card>
  );
}

/** What an empty column says: the first answer is still on its way, nothing matches the filter, or there is nothing. */
function emptyTextKey(loading: boolean, filtered: boolean): string {
  if (loading) return "common.loading";
  return filtered ? "board.emptyFiltered" : "board.empty";
}

function Column({ status, cards, meId, filtered, loading, note, slug, target, onKeyMove, readOnly, folds, folded, onExpand, order }: {
  status: ColumnId; cards: TicketCard[]; meId: string | undefined; filtered: boolean; loading: boolean; note?: ReactNode; slug: string; target: boolean;
  onKeyMove: (id: string, key: string) => boolean; readOnly: boolean; folds: FoldActions; folded: boolean; onExpand: () => void; order: readonly ColumnId[];
}) {
  const { t } = useT();
  const { setNodeRef } = useDroppable({ id: COL + status });
  const label = columnLabel(t, status);
  if (folded) return <CollapsedColumn status={status} count={cards.length} waiting={cards.filter((c) => c.waitingOn !== null && c.waitingOn.id === meId).length} target={target} onExpand={onExpand} />;
  const items = foldMenu(t, status, folds, order);
  return (
    <section className="column" data-status={status} aria-labelledby={`col-${status}`}>
      {status === READY && !readOnly ? (
        <ReadyHeader slug={slug} label={label} cards={cards} foldItems={items} />
      ) : status === "done" && !readOnly ? (
        <DoneHeader slug={slug} label={label} count={cards.length} foldItems={items} />
      ) : (
        <header className="column-header">
          <Chip.Status value={statusOfColumn(status)} iconOnly decorative />
          <h2 id={`col-${status}`} className="column-title" tabIndex={-1}>
            {label}
          </h2>
          <span className="badge" aria-label={t("board.columnLabel", { status: label, count: cards.length })}>
            {cards.length}
          </span>
          <Menu
            trigger="more"
            name={t("board.col.options", { status: label })}
            items={items}
          />
          {readOnly || status === READY ? null : <NewButton slug={slug} status={status} label={label} />}
        </header>
      )}
      <SortableContext items={cards.map((c) => c.id)} strategy={verticalListSortingStrategy}>
        <ul ref={setNodeRef} className={target ? "column-cards is-over" : "column-cards"} data-status={status}>
          {cards.map((c) => (
            <SortableCard key={c.id} card={c} slug={slug} meId={meId} onKeyMove={onKeyMove} readOnly={readOnly} />
          ))}
          {note}
          {cards.length === 0 ? (
            <li className="empty column-empty">
              <span className="empty-text">{t(emptyTextKey(loading, filtered))}</span>
            </li>
          ) : null}
        </ul>
      </SortableContext>
    </section>
  );
}

export function BoardView({ slug, columns, meId, filtered, onMove, readOnly = false, loading = false, subtasksFailed = false, onRetrySubtasks }: Props) {
  const { t } = useT();
  const mouse = useSensor(MouseSensor, { activationConstraint: { distance: 6 } });
  const touch = useSensor(TouchSensor, { activationConstraint: { delay: 220, tolerance: 8 } });
  const keyboard = useSensor(KeyboardSensor, {
    coordinateGetter: sortableKeyboardCoordinates,
    keyboardCodes: { start: ["Space"], cancel: ["Escape"], end: ["Space", "Enter"] },
  });
  /* Read-only: no sensor, so nothing can be lifted (always three arguments: the hook memoises on them). */
  const sensors = useSensors(readOnly ? null : mouse, readOnly ? null : touch, readOnly ? null : keyboard);
  const cards = useMemo(() => new Map(columns.flatMap((c) => c.tickets).map((c) => [c.id, c])), [columns]);
  const serverIds = useMemo(() => idsByStatus(columns), [columns]);
  const order = useMemo(() => columnOrder(columns), [columns]);
  const [drag, setDrag] = useState<{ id: string; ids: Ids } | null>(null);
  /* CL-272: the cards with questions waiting on a person come first in their column, for everyone: a display rule, never a stored position. While a card is dragged the
     STORED order is shown, so a drop computes its place from it and from nothing else. */
  const showCards = (list: TicketCard[]) => (drag === null ? liftAsked(list) : list);
  const dragRef = useRef(drag);
  dragRef.current = drag;
  const [announcement, setAnnouncement] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const focusId = useRef<string | null>(null);

  /* Folded columns (CL-129). Fold and unfold say so aloud and put the focus where the person is: the strip after a fold, the column's
     heading after an unfold. `sprung` is a strip a dragged card has rested on for SPRING_MS: open while the card is over it. */
  const colFolds = useColumnFolds(meId, slug);
  const [sprung, setSprung] = useState<ColumnId | null>(null);
  const springTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const focusAfter = useRef<{ strip?: ColumnId; heading?: ColumnId } | null>(null);
  const folded = (s: ColumnId) => colFolds.collapsed.has(s) && sprung !== s;
  const folds: FoldActions = {
    collapsed: colFolds.collapsed,
    fold: (s) => {
      focusAfter.current = { strip: s };
      colFolds.fold(s);
      setAnnouncement(t("board.a11y.collapsed", { status: columnLabel(t, s), count: serverIds[s].length }));
    },
    foldOthers: (s) => {
      colFolds.foldOthers(s, order);
      setAnnouncement(t("board.a11y.collapsedOthers"));
    },
    unfold: (s) => {
      focusAfter.current = { heading: s };
      colFolds.unfold(s);
      setAnnouncement(t("board.a11y.expanded", { status: columnLabel(t, s) }));
    },
    unfoldAll: () => {
      colFolds.unfoldAll();
      setAnnouncement(t("board.a11y.allExpanded"));
    },
  };
  useEffect(() => {
    const want = focusAfter.current;
    if (!want) return;
    focusAfter.current = null;
    const el = want.strip ? root.current?.querySelector<HTMLElement>(`[data-strip="${want.strip}"]`) : root.current?.querySelector<HTMLElement>(`#col-${want.heading}`);
    el?.focus();
  }, [colFolds.collapsed]);
  useEffect(() => () => clearTimeout(springTimer.current), []);
  /* Over a folded strip long enough: open it. Over anything else: fold back the one that sprang. */
  const watchSpring = (over: ColumnId | undefined) => {
    clearTimeout(springTimer.current);
    if (over && colFolds.collapsed.has(over) && sprung !== over) {
      if (sprung) setSprung(null); /* from one sprung strip to the next: the first folds at once */
      springTimer.current = setTimeout(() => {
        setSprung(over);
        setAnnouncement(t("board.a11y.sprung", { status: columnLabel(t, over) }));
      }, SPRING_MS);
    } else if (sprung && over !== sprung) setSprung(null);
  };

  /* After a keyboard move the card lands in another column (a new element): give it the focus back. */
  useEffect(() => {
    if (!focusId.current) return;
    root.current?.querySelector<HTMLElement>(`[data-card-id="${focusId.current}"]`)?.focus();
    focusId.current = null;
  }, [columns]);

  const ids = drag?.ids ?? serverIds;
  const activeStatus = drag ? containerOf(drag.ids, drag.id) : undefined;
  const originStatus = drag ? columnOfCard(columns, drag.id) : undefined;
  const statusLabel = (s: ColumnId | undefined) => (s ? columnLabel(t, s) : "");
  const keyOf = (id: UniqueIdentifier) => cards.get(String(id))?.key ?? String(id);

  /* Pointer first (the column under the cursor), then overlap; over a column, the closest card in it. */
  const collision: CollisionDetection = (args) => {
    const hits = pointerWithin(args);
    let overId = getFirstCollision(hits.length ? hits : rectIntersection(args), "id");
    if (overId === null) return [];
    const status = statusOfDroppable(overId);
    const current = dragRef.current;
    if (status && current && (current.ids[status] ?? []).length) {
      const inColumn = args.droppableContainers.filter((c) => c.id !== overId && (current.ids[status] ?? []).includes(String(c.id)));
      overId = closestCenter({ ...args, droppableContainers: inColumn })[0]?.id ?? overId;
    }
    return [{ id: overId }];
  };

  const onDragOver = ({ active, over }: DragOverEvent) => {
    const cur = dragRef.current;
    if (!cur) return;
    if (!over) return watchSpring(undefined);
    const from = containerOf(cur.ids, active.id);
    const to = containerOf(cur.ids, over.id);
    watchSpring(to);
    if (!from || !to || from === to) return;
    const src = cur.ids[from].filter((x) => x !== active.id);
    const dst = [...cur.ids[to]];
    let index = dst.length;
    if (folded(to)) index = 0; /* a card dropped on a strip lands at the top of the column */
    else if (!statusOfDroppable(over.id)) {
      const translated = active.rect.current.translated;
      const below = translated ? translated.top + translated.height / 2 > over.rect.top + over.rect.height / 2 : false;
      index = dst.indexOf(String(over.id)) + (below ? 1 : 0);
    }
    dst.splice(index, 0, String(active.id));
    setDrag({ id: cur.id, ids: { ...cur.ids, [from]: src, [to]: dst } });
  };

  const announcements: Announcements = {
    onDragStart: ({ active }) => t("board.a11y.picked", { key: keyOf(active.id) }),
    onDragOver: ({ active, over }) => {
      const cur = dragRef.current;
      return over && cur ? t("board.a11y.over", { key: keyOf(active.id), status: statusLabel(containerOf(cur.ids, over.id)) }) : undefined;
    },
    onDragEnd: ({ active, over }) => {
      const cur = dragRef.current;
      return over && cur ? t("board.a11y.dropped", { key: keyOf(active.id), status: statusLabel(containerOf(cur.ids, over.id)) }) : undefined;
    },
    onDragCancel: ({ active }) => t("board.a11y.cancelled", { key: keyOf(active.id) }),
  };

  const onDragEnd = ({ active, over }: DragOverEvent) => {
    const cur = dragRef.current;
    clearTimeout(springTimer.current);
    setSprung(null);
    setDrag(null);
    const card = cards.get(String(active.id));
    if (!over || !cur || !card) return;
    const status = containerOf(cur.ids, active.id);
    if (!status) return;
    let list = cur.ids[status];
    if (!statusOfDroppable(over.id) && over.id !== active.id && list.includes(String(over.id))) {
      list = arrayMove(list, list.indexOf(String(active.id)), list.indexOf(String(over.id)));
    }
    const at = list.indexOf(String(active.id));
    const afterId = at > 0 ? list[at - 1] : null;
    const origin = columnOfCard(columns, card.id) ?? card.status;
    const before = serverIds[origin] ?? [];
    const beforeAfter = before.indexOf(card.id) > 0 ? before[before.indexOf(card.id) - 1] : null;
    if (status === origin && afterId === beforeAfter) return;
    onMove({ id: card.id, key: card.key, status, afterId, version: card.version });
  };

  const onKeyMove = (id: string, key: string) => {
    if (readOnly) return false;
    const card = cards.get(id);
    const placement = keyboardPlacement(columns, id, key);
    if (!card || !placement) return false;
    /* Into a folded column the card is out of sight: the focus goes to its strip. */
    if (colFolds.collapsed.has(placement.status)) focusAfter.current = { strip: placement.status };
    else focusId.current = id;
    setAnnouncement(t(colFolds.collapsed.has(placement.status) ? "board.a11y.movedCollapsed" : "board.a11y.moved", { key: card.key, status: statusLabel(placement.status) }));
    onMove({ id, key: card.key, ...placement, version: card.version });
    return true;
  };

  /* Plain arrows on a focused card select the next one (CL-15). Not during a drag, not with a modifier (Alt+arrow moves). */
  const onArrowSelect = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.defaultPrevented || dragRef.current || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || !isArrow(e.key)) return;
    const from = (e.target as HTMLElement).closest<HTMLElement>("[data-card-id]");
    if (!from || !root.current) return;
    const lists = [...root.current.querySelectorAll<HTMLElement>("ul.column-cards")].map((ul) => [...ul.querySelectorAll<HTMLElement>("[data-card-id]")]);
    const next = neighbour(lists.map((els) => els.map((el) => el.dataset.cardId ?? "")), from.dataset.cardId ?? "", e.key);
    e.preventDefault(); /* also at an edge: the page must not scroll under a selection */
    if (next) lists.flat().find((el) => el.dataset.cardId === next)?.focus();
  };

  const dragged = drag ? cards.get(drag.id) : undefined;
  return (
    <div ref={root} onKeyDown={onArrowSelect}>
      {order.includes(READY) ? <DeployPanel slug={slug} /> : null}
      <DndContext
        sensors={sensors}
        collisionDetection={collision}
        accessibility={{ announcements, screenReaderInstructions: { draggable: t("board.a11y.instructions") } }}
        onDragStart={({ active }) => setDrag({ id: String(active.id), ids: serverIds })}
        onDragOver={onDragOver}
        onDragEnd={onDragEnd}
        onDragCancel={() => {
          clearTimeout(springTimer.current);
          setSprung(null);
          setDrag(null);
        }}
      >
        <div className="board" data-testid="board" data-readonly={readOnly ? "" : undefined} style={colFolds.collapsed.size ? { gridTemplateColumns: order.map((s) => (folded(s) ? "var(--strip-w)" : "var(--col-w)")).join(" ") } : undefined}>
          {order.map((s) => (
            <Column
              key={s}
              status={s}
              slug={slug}
              meId={meId}
              filtered={filtered}
              loading={loading}
              note={s === "review" && subtasksFailed ? (
                <li className="empty column-empty" role="alert">
                  <span className="empty-text">{t("board.subtasksLoadError")}</span>
                  <Button size="sm" onClick={onRetrySubtasks}>{t("board.retry")}</Button>
                </li>
              ) : undefined}
              target={drag !== null && activeStatus === s && originStatus !== s}
              cards={showCards((ids[s] ?? []).map((id) => cards.get(id)).filter((c): c is TicketCard => c !== undefined))}
              onKeyMove={onKeyMove}
              readOnly={readOnly}
              folds={folds}
              folded={folded(s)}
              onExpand={() => folds.unfold(s)}
              order={order}
            />
          ))}
        </div>
        <DragOverlay dropAnimation={null}>
          {dragged ? (
            <Card variant="kanban" className="is-overlay" {...cardStateAttrs(dragged, meId)}>
              <CardContent card={dragged} meId={meId} />
            </Card>
          ) : null}
        </DragOverlay>
      </DndContext>
      <div className="sr-only" aria-live="assertive">
        {announcement}
      </div>
    </div>
  );
}
