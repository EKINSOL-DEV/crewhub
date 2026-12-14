/* Board per project (PLAN §6, §9): header, tabs, filters synced to the URL, five columns with drag and drop. The board is
   writable only once the project is known to be active; until then, and for an archived project (CL-26, with a banner), it is
   read-only. */
import { useEffect } from "react";
import { useParams } from "react-router-dom";
import { ApiError } from "../api/client";
import { ArchivedBanner, ProjectLookupError, useProjectState } from "../components/board/ArchivedProject";
import { BoardView } from "../components/board/BoardView";
import { FilterBar } from "../components/board/FilterBar";
import { TicketCheckLine } from "../components/board/TicketCheckLine";
import { rememberBoardFilters } from "../components/board/boardFilters";
import { filtersQuery, hasFilters, useTicketFilters } from "../components/board/filters";
import { countCards } from "../components/board/board-ops";
import { useBoardWithReviewSubtasks } from "../api/board";
import { useBoardMove } from "../components/board/useBoardMove";
import { ProjectTabs } from "../components/board/ProjectHeader";
import { Button } from "../components/primitives";
import { ProjectNotFound } from "../components/ProjectNotFound";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import BoardPhone from "../mobile/pages/Board";
import { useSession } from "../state/session";
import "../components/board/board.css";

/* CL-474: under 40rem the phone view (src/mobile) shows the one status at a time; the desktop one below is unchanged. The layout is picked once, when the page mounts. */
/** The filter bar's count: not known (no count is shown) while the board's first answer is on its way. */
const shownCount = (pending: boolean, columns: Parameters<typeof countCards>[0]): number | null => (pending ? null : countCards(columns));

export default function BoardPage() {
  return usePageLayout() ? <BoardPhone /> : <DesktopBoard />;
}

function DesktopBoard() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const { principal } = useSession();
  const { filters, setFilters, search } = useTicketFilters();
  const project = useProjectState(slug);
  const board = useBoardWithReviewSubtasks(slug, filters);
  const shown = filtersQuery(filters);
  useEffect(() => rememberBoardFilters(slug, filters), [slug, shown]); // eslint-disable-line react-hooks/exhaustive-deps -- `shown` is the filters' value
  const missing = project.state === "missing" || (board.error instanceof ApiError && board.error.status === 404);
  const readOnly = project.state !== "active";
  const columns = board.data?.columns ?? [];

  const onMove = useBoardMove(slug, columns);

  return (
    <main data-testid="page-board">
      <div className="page page-board">
        {missing ? (
          <ProjectNotFound />
        ) : project.state === "error" ? (
          <ProjectLookupError onRetry={project.retry} />
        ) : (
          <>
            <ProjectTabs slug={slug} search={search} current="board" archived={project.archived} />
            {project.archived ? <ArchivedBanner project={project.archived} /> : null}
            <TicketCheckLine slug={slug} />
            <FilterBar slug={slug} filters={filters} onChange={setFilters} count={shownCount(board.isPending, columns)} />
            {board.isError && !board.data ? (
              <div className="empty board-state" role="alert">
                <span className="empty-text">{t("board.loadError")}</span>
                <Button size="sm" onClick={() => void board.refetch()}>{t("board.retry")}</Button>
              </div>
            ) : (
              <>
                <BoardView slug={slug} columns={columns} meId={principal?.id} filtered={hasFilters(filters)} onMove={onMove} readOnly={readOnly} loading={board.isPending} subtasksFailed={board.subtasksFailed} onRetrySubtasks={board.retrySubtasks} />
                {readOnly ? null : <p className="hint board-hint">{t("board.hint")}</p>}
              </>
            )}
          </>
        )}
      </div>
    </main>
  );
}
