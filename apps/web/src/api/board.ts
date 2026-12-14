/* The board router's api module (`/api/board/{slug}`): the columns of a project's board. Key ["board", slug, filterQuery], so the event stream can invalidate by prefix
   (state/events.tsx). The moves are the tickets router's (components/board/queries.ts, `useMoveTicket`). */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { api } from "./client";
import { boardKeys } from "./keys";
import { useAuthed } from "./session";
import type { BoardResponse } from "./types";
import { withQuery } from "./urls";
import { filtersQuery, type TicketFilters } from "../components/board/filters";
import { withReviewSubtasks } from "../components/board/reviewSubtasks";

const enc = encodeURIComponent;

/* The board's request, shared by the board page and anyone who needs the same columns (fetchQuery, or a ticket page that reads the Review order). */
export const boardQuery = (slug: string, filters: TicketFilters) => {
  const qs = filtersQuery(filters);
  return { queryKey: boardKeys.view(slug, qs), queryFn: () => api.get<BoardResponse>(withQuery(`/api/board/${enc(slug)}`, qs)) };
};

export function useBoard(slug: string, filters: TicketFilters, enabled = true) {
  return useQuery({
    ...boardQuery(slug, filters),
    placeholderData: keepPreviousData,
    enabled: useAuthed() && enabled,
  });
}

/* CL-719: the board as a person sees it: with the Subtasks filter off, the Review column also holds the subtasks that are in Review (a second request of the
   same filters with `subtasks: "only"`; its key is ["board", slug, query] too, so the event stream and a move refresh both). While the second answer is on its
   way the tickets stand as they do today; if it fails the tickets stand and `subtasksFailed` says so (`retrySubtasks` asks again). */
export function useBoardWithReviewSubtasks(slug: string, filters: TicketFilters, enabled = true) {
  const board = useBoard(slug, filters, enabled);
  const wanted = filters.subtasks === "";
  const subtasks = useBoard(slug, { ...filters, subtasks: "only" }, enabled && wanted);
  const columns = board.data?.columns;
  const extra = wanted ? subtasks.data?.columns : undefined;
  const data = useMemo(() => (columns ? { ...board.data, columns: withReviewSubtasks(columns, extra) } : undefined), [board.data, columns, extra]);
  return { ...board, data, subtasksFailed: wanted && subtasks.isError && !subtasks.data, retrySubtasks: () => void subtasks.refetch() };
}
