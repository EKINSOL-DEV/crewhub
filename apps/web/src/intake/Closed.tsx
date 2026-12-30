/** The requests that ended, for a triager: read only when asked for, a page at a time, newest first. */
import { useState } from "react";
import { useInfiniteQuery } from "@tanstack/react-query";
import type { IntakeClient } from "../api/intake";
import { Button, Card } from "../components/primitives";
import { useT } from "../i18n";
import { useDirectory } from "./Directory";
import { ClosedRequest, Unreadable } from "./Requests";

export function Closed({ api }: { api: IntakeClient }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const person = useDirectory()?.personId;
  const found = useInfiniteQuery({
    queryKey: ["intake-closed", person, api.projectId],
    enabled: open,
    queryFn: ({ pageParam }) => api.closed(pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next ?? undefined,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  });
  const rows = found.data?.pages.flatMap((page) => page.requests) ?? [];
  const unreadable = [...new Set(found.data?.pages.flatMap((page) => page.unreadable))];
  return <section className="stack">
    <div className="cluster"><Button size="sm" expanded={open} onClick={() => setOpen(!open)}>{t(open ? "intake.closed.hide" : "intake.closed.show")}</Button></div>
    {open && <>
      {found.isError && <p role="alert">{t("intake.loadError")}</p>}
      {found.isLoading && <p role="status">{t("common.loading")}</p>}
      {found.isSuccess && rows.length + unreadable.length === 0 && <Card.State>{t("intake.closed.none")}</Card.State>}
      <Unreadable keys={unreadable} damaged={found.data?.pages.flatMap((page) => page.damaged)} />
      {rows.map((item) => <ClosedRequest key={item.request.requestId} item={item} />)}
      {found.hasNextPage && <div className="cluster"><Button size="sm" disabled={found.isFetchingNextPage} onClick={() => void found.fetchNextPage()}>{t("intake.closed.more")}</Button></div>}
    </>}
  </section>;
}
