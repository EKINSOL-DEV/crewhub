/* CL-610.10 (top fix 10): the tickets of one release on a phone. The desktop table lost two of its five columns under 560 px and its status chip was still cut by the card's
   edge; here each ticket is the kit's row-stack, as in every other phone list: the status icon, the whole title, then `key · kind · closed 3d` (everything the table has),
   and the row opens the ticket. In the release's own order (the table's sort headers are a desktop thing). */
import { Link } from "react-router-dom";
import type { Release } from "../api/types";
import { Icon } from "../components/Icon";
import { Card, Chip } from "../components/primitives";
import { useT } from "../i18n";
import "./phone.css";
import { formatAgo } from "../lib/time";

export function ReleaseTicketsPhone({ release }: { release: Release }) {
  const { t } = useT();
  return (
    <Card>
      <Card.Header title={t("release.tickets.title")} headingLevel={2} />
      <ul className="phone-list" aria-label={t("release.tickets.table")}>
        {release.tickets.map((k) => (
          <li key={k.id} data-key={k.key}>
            <Link className="row-stack" to={`/t/${k.key}`}>
              <Chip.Status value={k.status} iconOnly />
              <span className="row-stack-title">{k.title}</span>
              <span className="row-stack-meta">{[k.key, t(`kind.${k.kind}`), k.closedAt ? t("release.tickets.closedAgo", { when: formatAgo(t, k.closedAt, { sentence: true }) }) : ""].filter(Boolean).join(" · ")}</span>
              <span className="trail"><Icon name="chevron-right" /></span>
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
