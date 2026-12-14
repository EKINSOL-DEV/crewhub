/* The status dots of a sidebar project row (CL-117): In Progress and Review, the board's status icons with their counts. A dot
   opens the search's result strips (key, title, status) for that project and status: on hover, on keyboard focus, or on a tap.
   A strip opens the ticket. The rows are fetched only while the list is open. A zero is dimmed and does not open. */
import { useStatusStrips } from "../../api/tickets";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import type { ProjectOut, Status } from "../../api/types";
import { useT } from "../../i18n";
import { Icon, type IconName } from "../Icon";
import { Chip, kitStatus, Menu } from "../primitives";

export const DOT_STATUSES = ["in_progress", "review"] as const satisfies readonly Status[];
export const DOT_SHOWN = 20;

function StatusDot({ p, status }: { p: ProjectOut; status: (typeof DOT_STATUSES)[number] }) {
  const { t } = useT();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const count = p.counts[status] ?? 0;
  const found = useStatusStrips(p.slug, status, DOT_SHOWN, open && count > 0);
  const label = t(`status.${status}`);
  const rows = (found.data?.tickets ?? []).map((r) => ({
    value: r.id, label: r.key, hint: r.title,
    trail: <Chip.Status value={r.status} resolution={r.resolution} />,
    onSelect: () => void navigate(`/t/${r.key}`),
  }));
  const note = found.isError ? t("nav.dot.error") : found.isSuccess ? t("nav.dot.none", { status: label }) : t("search.searching");
  return (
    <Menu
      trigger="strips"
      button={{
        icon: <Icon name={`st-${kitStatus(status)}` as IconName} size="sm" />,
        label: count,
        ariaLabel: t("nav.dot.label", { name: p.name, status: label, n: count }),
        className: "nav-dot",
        disabled: count === 0,
      }}
      name={t("nav.dot.list", { name: p.name, status: label })}
      items={rows}
      note={note}
      foot={count > DOT_SHOWN ? t("nav.dot.cut", { shown: DOT_SHOWN, n: count }) : rows.length === 1 ? t("search.count.one") : t("search.count", { n: rows.length })}
      onOpenChange={setOpen}
    />
  );
}

export function ProjectDots({ p }: { p: ProjectOut }) {
  return (
    <div className="nav-dots">
      {DOT_STATUSES.map((status) => (
        <span key={status} className="nav-dot-wrap" data-status={kitStatus(status)}>
          <StatusDot p={p} status={status} />
        </span>
      ))}
    </div>
  );
}
