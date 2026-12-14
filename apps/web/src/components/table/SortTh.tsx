/* A sortable column header (CL-275): a `<th>` whose label is a Button of the variant `sort` (`.btn-sort`, the kit's Button, no new component), so it is
   reachable and operable by keyboard and screen reader. `aria-sort` on the cell says which column is sorted and how; the arrow shows it and the
   sr-only words say it too. Inactive headers show nothing but the label (an arrow on hover and focus). */
import type { ReactNode } from "react";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Button } from "../primitives";
import type { SortState } from "./sort";

export function SortTh<C extends string>({ col, sort, onSort, className, children }: { col: C; sort: SortState<C> | null; onSort: (col: C) => void; className?: string; children: ReactNode }) {
  const { t } = useT();
  const dir = sort?.col === col ? sort.dir : null;
  return (
    <th className={className} aria-sort={dir === "asc" ? "ascending" : dir === "desc" ? "descending" : undefined} data-sortable>
      <Button variant="sort" onClick={() => onSort(col)} data-sorted={dir ?? undefined}>
        <span>{children}</span>
        <Icon name={dir === "desc" ? "arrow-down" : "arrow-up"} size="sm" />
        {dir ? <span className="sr-only">{t(dir === "asc" ? "table.sorted.asc" : "table.sorted.desc")}</span> : null}
      </Button>
    </th>
  );
}
