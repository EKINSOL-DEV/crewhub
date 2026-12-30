/* On the Dashboard, for an admin: the project roles are on and these projects have no first version of theirs, so only an admin can work in them. An older
   version of crewhub makes such a project. The owner gives the first version with the dialog that Settings, Features has too. */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { healthKeys } from "../../api/keys";
import type { HealthResponse } from "../../api/types";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Button, Card } from "../primitives";
import { FirstVersionDialog } from "../settings/FirstVersionDialog";

export function NoFirstVersion({ found }: { found: NonNullable<HealthResponse["noFirstVersion"]> }) {
  const { t } = useT();
  const { isOwner } = useSession();
  const qc = useQueryClient();
  const [open, setOpen] = useState<string | null>(null);
  const one = found.more === 1;
  return (
    <>
      {found.projects.map(({ slug, name }) => (
        <Card.State key={slug} role="status" data-testid="no-first-version">
          {t("watchdog.card.noFirstVersion", { project: name })}{" "}
          {isOwner ? <span className="cluster"><Button size="sm" aria-label={t("firstVersion.openFor", { project: name })} onClick={() => setOpen(slug)}>{t("firstVersion.open")}</Button></span> : t("watchdog.card.noFirstVersion.owner")}
        </Card.State>
      ))}
      {found.more > 0 ? (
        <Card.State data-testid="no-first-version-more">
          {t(one ? "watchdog.card.noFirstVersion.moreOne" : "watchdog.card.noFirstVersion.more", { n: String(found.more) })}{" "}
          <Link to="/settings/features">{t(one ? "watchdog.card.noFirstVersion.seeOne" : "watchdog.card.noFirstVersion.see")}</Link>
        </Card.State>
      ) : null}
      {open ? <FirstVersionDialog slug={open} onClose={() => setOpen(null)} onGiven={() => { setOpen(null); void qc.invalidateQueries({ queryKey: healthKeys.noFirstVersion }); }} /> : null}
    </>
  );
}
