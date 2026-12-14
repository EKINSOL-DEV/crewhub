/* CL-151: after a person moves a ticket from Review to Done on this page, the side panel (and the phone bar) offers "Next in Review" once: the next
   ticket of the project's Review column as the board shows it, or a quiet line when none is left. CL-157: it stands in the place of the Done button
   (row 2 of the actions card, full width, primary, the same height; on the phone the first slot of the bar). The page decides (it holds the state of
   this page session and the order of the column from before the move); this is the region and the focus. The region is mounted in every state so that
   what appears in it is announced, once; the focus goes to the button (or the quiet line) when it appears, as the Done button that was pressed is gone. */
import { useEffect, useRef } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button } from "../primitives";
import { useBoardWithReviewSubtasks } from "../../api/board";
import type { TicketFilters } from "../board/filters";

/** What the region says: undefined = nothing, null = the Review column has nothing else, a key = the ticket to go to. */
export type NextTarget = { key: string } | null | undefined;

/** The project's Review column as the board shows it (same filters, same cache key), fetched only while it matters. */
export function useReviewColumn(slug: string, filters: TicketFilters, active: boolean) {
  const board = useBoardWithReviewSubtasks(slug, filters, slug !== "" && active); // CL-719: the subtasks in Review stand after the tickets, as on the board
  const live = board.data?.columns.find((c) => c.status === "review" && (c.column === undefined || c.column === "review"))?.tickets ?? null;
  return { live, updatedAt: board.dataUpdatedAt, refetch: board.refetch };
}

export function NextReview({ target, variant }: { target: NextTarget; variant?: "phone" | "bar" }) {
  const { t } = useT();
  const box = useRef<HTMLDivElement>(null);
  const said = useRef<string | null>(null);
  const word = target === undefined ? null : target === null ? "none" : target.key;
  useEffect(() => {
    if (word === null) { said.current = null; return; }
    if (said.current === word) return; // once: a later render of the same answer takes no focus again
    said.current = word;
    box.current?.querySelector<HTMLElement>('[data-testid="next-review"], [data-testid="next-review-none"]')?.focus();
  }, [word]);
  return (
    <div className="next-review" role="status" data-variant={variant} ref={box}>
      {target ? (
        <Button variant="primary" size={variant === "bar" ? "sm" : undefined} to={`/t/${target.key}`} data-testid="next-review">
          {t("ticket.nextReview.button")}
          <Icon name="arrow-right" size="sm" />
        </Button>
      ) : target === null ? (
        <span className="subtle" tabIndex={-1} data-testid="next-review-none">{t("ticket.nextReview.none")}</span>
      ) : null}
    </div>
  );
}
