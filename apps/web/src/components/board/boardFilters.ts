/* The filters the board of a project was last shown with, for this browser tab (sessionStorage): the ticket page's "Next in Review" reads the same
   Review column the board shows, so it never offers a ticket the board hides. The URL stays the board's own source; this only remembers it. */
import { EMPTY_FILTERS, filtersQuery, parseFilters, type TicketFilters } from "./filters";

const key = (slug: string) => `chl.board.filters.${slug}`;

export function rememberBoardFilters(slug: string, filters: TicketFilters): void {
  try {
    sessionStorage.setItem(key(slug), filtersQuery(filters));
  } catch {
    /* private window, blocked storage: the default board is used */
  }
}

export function recallBoardFilters(slug: string): TicketFilters {
  try {
    const saved = sessionStorage.getItem(key(slug));
    return saved ? parseFilters(new URLSearchParams(saved)) : EMPTY_FILTERS;
  } catch {
    return EMPTY_FILTERS;
  }
}
