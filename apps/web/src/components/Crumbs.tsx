/* CL-610.11: the way back on a sub-page, as the kit's own `.breadcrumb` (kit.css: an ordered list, a "/" between the items). Every item but the last is a real link; the last, the
   page you are on, is plain text. A composition of the kit's class, not a new primitive and no CSS of its own; one line per page. */
import { Link } from "react-router-dom";
import { useT } from "../i18n";

export interface Crumb {
  label: string;
  to?: string; // none on the last crumb: the current page
}

export function Crumbs({ items }: Readonly<{ items: readonly Crumb[] }>) {
  const { t } = useT();
  return (
    <nav aria-label={t("ticket.breadcrumb")} data-testid="crumbs">
      <ol className="breadcrumb">
        {items.map((c) => (
          <li key={c.to ?? "here"} aria-current={c.to ? undefined : "page"}>
            {c.to ? <Link to={c.to}>{c.label}</Link> : c.label}
          </li>
        ))}
      </ol>
    </nav>
  );
}
