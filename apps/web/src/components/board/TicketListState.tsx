import type { useTicketList } from "../../api/tickets";
import { useT } from "../../i18n";
import { Button, Card } from "../primitives";

/** A failed request is not an empty list. Keep existing rows visible, and retry the request that failed. */
export function TicketListState({ list, className }: {
  list: Pick<ReturnType<typeof useTicketList>, "isPending" | "isError" | "isFetching" | "isFetchNextPageError" | "data" | "refetch" | "fetchNextPage">;
  className?: string;
}) {
  const { t } = useT();
  if (list.isPending) return <Card.State className={className} role="status">{t("common.loading")}</Card.State>;
  if (!list.isError) return null;
  const key = list.isFetchNextPageError ? "list.moreError" : list.data ? "list.refreshError" : "list.loadError";
  return (
    <Card.State className={className} role="alert">
      {t(key)}{" "}
      <Button size="sm" disabled={list.isFetching} onClick={() => void (list.isFetchNextPageError ? list.fetchNextPage() : list.refetch())}>
        {t("board.retry")}
      </Button>
    </Card.State>
  );
}
