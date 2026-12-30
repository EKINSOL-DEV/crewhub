/* The project board on a phone (CL-474 slice 6): ONE status at a time. A scrolling segmented row of the statuses with their counts on top (a swipe on the rows
   goes to the next or the previous one), the column under it as two-line rows, and a Move sheet from each row's more button instead of a drag (a drag fights
   the scroll). The same hooks as the desktop board (useBoard, the move action in useBoardMove, the URL-synced filters), so a move the desktop refuses is
   refused here too; the filters are one sheet behind the app bar's button (FilterSheet). */
import { useCallback, useEffect, useRef, useState, type MouseEvent, type TouchEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { ApiError } from "../../api/client";
import type { BoardColumn, Status, TicketCard } from "../../api/types";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../../components/board/ArchivedProject";
import { colId, columnOrder, READY, statusOfColumn, type ColumnId } from "../../components/board/board-ops";
import { rememberBoardFilters } from "../../components/board/boardFilters";
import { filtersQuery, hasFilters, useTicketFilters } from "../../components/board/filters";
import { useBoardWithReviewSubtasks } from "../../api/board";
import { TicketCheckLine } from "../../components/board/TicketCheckLine";
import { UnreadDot } from "../../components/board/UnreadDot";
import { useBoardMove } from "../../components/board/useBoardMove";
import { DeployPanel, ReadyPutLive } from "../../components/deploy/DeployColumn";
import { Icon, type IconName } from "../../components/Icon";
import { Button, Chip } from "../../components/primitives";
import { kitStatus } from "../../components/primitives/Chip";
import { ProjectNotFound } from "../../components/ProjectNotFound";
import { useT } from "../../i18n";
import { CardSheet, ChoiceList } from "../CardSheet";
import { FilterSheet } from "../FilterSheet";
import { useProjectBar } from "../projectBar";
import "../phone.css";
import "./projectphone.css";

const SWIPE_PX = 60;

export default function BoardPhone() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const { filters, setFilters, search } = useTicketFilters();
  const project = useProjectState(slug);
  const board = useBoardWithReviewSubtasks(slug, filters);
  const shown = filtersQuery(filters);
  useEffect(() => rememberBoardFilters(slug, filters), [slug, shown]); // eslint-disable-line react-hooks/exhaustive-deps -- `shown` is the filters' value
  const columns = board.data?.columns ?? [];
  const onMove = useBoardMove(slug, columns);
  const missing = project.state === "missing" || (board.error instanceof ApiError && board.error.status === 404);
  const readOnly = project.state !== "active";
  const order = columnOrder(columns);
  const cards = (id: ColumnId): TicketCard[] => columns.find((c: BoardColumn) => colId(c) === id)?.tickets ?? [];
  /* The column on show: the one picked, else the first that has a ticket (the first of all when the board is empty). */
  const [picked, setPicked] = useState<ColumnId | null>(null);
  const column: ColumnId = picked ?? order.find((id) => cards(id).length > 0) ?? order[0];
  const label = (id: ColumnId) => (id === READY ? t("board.ready.title") : t(`status.${id}`));
  const icon = (id: ColumnId) => `st-${kitStatus(statusOfColumn(id) as Status)}` as IconName;

  /* Which sheet is open, and the element that opened it (the sheet gives it the focus back). */
  const [sheet, setSheet] = useState<{ kind: "filters" } | { kind: "move"; card: TicketCard } | null>(null);
  const [opener, setOpener] = useState<HTMLElement | null>(null);
  /* Stable (the setters are): it goes into the app bar's action, and a new function on every render would set the bar on every render, for ever. */
  const openFilters = useCallback((el: HTMLElement) => {
    setOpener(el);
    setSheet({ kind: "filters" });
  }, []);
  useProjectBar({ slug, current: "board", archived: project.archived, search, filtersOn: countFilters(filters), onFilters: openFilters });

  /* A swipe along the rows goes to the next or the previous status; a mostly vertical move is the page's scroll and is left alone. */
  const start = useRef<{ x: number; y: number } | null>(null);
  const onTouchStart = (e: TouchEvent) => {
    start.current = { x: e.touches[0].clientX, y: e.touches[0].clientY };
  };
  const onTouchEnd = (e: TouchEvent) => {
    const s = start.current;
    start.current = null;
    if (!s) return;
    const dx = e.changedTouches[0].clientX - s.x;
    const dy = e.changedTouches[0].clientY - s.y;
    if (Math.abs(dx) < SWIPE_PX || Math.abs(dy) > Math.abs(dx) / 2) return;
    const next = order[order.indexOf(column) + (dx < 0 ? 1 : -1)];
    if (next) setPicked(next);
  };
  const bar = useRef<HTMLDivElement>(null);
  useEffect(() => {
    bar.current?.querySelector<HTMLElement>('[aria-pressed="true"]')?.scrollIntoView?.({ block: "nearest", inline: "center" });
  }, [column]);

  if (missing)
    return (
      <main data-testid="page-board">
        <ProjectNotFound />
      </main>
    );
  if (project.state === "error")
    return (
      <main data-testid="page-board">
        <ProjectLookupError onRetry={project.retry} />
      </main>
    );
  const rows = cards(column);
  const moveFrom = (card: TicketCard) => (e: MouseEvent<HTMLElement>) => {
    setOpener(e.currentTarget);
    setSheet({ kind: "move", card });
  };
  return (
    <main data-testid="page-board">
      <div className="phone-page phone-project">
        {project.archived ? <ArchivedBanner project={project.archived} /> : null}
        <div className="segmented-scroll" role="group" aria-label={t("ticket.new.status")} ref={bar}>
          {order.map((id) => (
            <Button key={id} variant="segmented" pressed={id === column} onClick={() => setPicked(id)}>
              {label(id)} <span className="n">{cards(id).length}</span>
            </Button>
          ))}
        </div>
        {order.includes(READY) ? <DeployPanel slug={slug} /> : null}
        {column === READY && !readOnly ? <ReadyPutLive slug={slug} count={rows.length} /> : null}
        {board.isPending ? <p className="phone-empty" role="status">{t("common.loading")}</p> : null}
        {board.isError && !board.data ? (
          <div className="phone-empty" role="alert">
            {t("board.loadError")} <Button size="sm" onClick={() => void board.refetch()}>{t("board.retry")}</Button>
          </div>
        ) : null}
        {column === "review" && board.subtasksFailed ? (
          <div className="phone-empty" role="alert">
            {t("board.subtasksLoadError")} <Button size="sm" onClick={board.retrySubtasks}>{t("board.retry")}</Button>
          </div>
        ) : null}
        {board.isSuccess && rows.length === 0 ? <p className="phone-empty">{hasFilters(filters) ? t("board.emptyFiltered") : t("board.empty")}</p> : null}
        {rows.length > 0 ? (
          <ul className="phone-list" aria-label={label(column)} data-testid="board-column" onTouchStart={onTouchStart} onTouchEnd={onTouchEnd}>
            {rows.map((k) => {
              const loud = k.priority === "urgent" || k.priority === "high";
              const meta = [k.key, k.pluginStatus?.title, k.labels[0]?.name, k.assignee?.displayName ?? t("filter.unassigned").toLowerCase(), loud ? t(`priority.${k.priority}`) : ""].filter(Boolean).join(" · ");
              return (
                <li key={k.id} className="phone-row">
                  <Link className="row-stack" to={`/t/${k.key}`}>
                    <Chip.Status value={k.status} resolution={k.resolution} iconOnly />
                    <span className="row-stack-title">{k.unread ? <UnreadDot /> : null}{k.title}</span>
                    <span className="row-stack-meta">{meta}</span>
                  </Link>
                  {readOnly ? null : <Button variant="ghost" size="sm" iconOnly icon={<Icon name="more" />} aria-label={t("mobile.moveTicket", { key: k.key })} aria-haspopup="dialog" onClick={moveFrom(k)} />}
                </li>
              );
            })}
          </ul>
        ) : null}
        <TicketCheckLine slug={slug} />
      </div>
      {sheet?.kind === "filters" && opener ? <FilterSheet slug={slug} filters={filters} onChange={setFilters} onClose={() => setSheet(null)} opener={opener} /> : null}
      {sheet?.kind === "move" ? (
        <CardSheet title={t("mobile.moveTo", { key: sheet.card.key })} opener={opener} onClose={() => setSheet(null)}>
          <ChoiceList
            title={t("mobile.moveTo", { key: sheet.card.key })}
            choices={order.map((id) => ({ value: id, label: label(id), icon: icon(id) }))}
            value={column}
            onPick={(v) => {
              const card = sheet.card;
              setSheet(null);
              if (v !== column) onMove({ id: card.id, key: card.key, status: v as ColumnId, afterId: null, version: card.version });
            }}
          />
        </CardSheet>
      ) : null}
    </main>
  );
}

/* How many filters are on, for the app bar's button. */
function countFilters(f: ReturnType<typeof useTicketFilters>["filters"]): number {
  return f.assignee.length + f.label.length + f.priority.length + f.kind.length + f.state.length + f.milestone.length + f.resolution.length + (f.subtasks ? 1 : 0) + (f.q ? 1 : 0);
}
