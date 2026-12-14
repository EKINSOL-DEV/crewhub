/* Team overview (T12): every herdr session, its lead lanes and their workers, from GET /api/team.
   Live through `team.updated`, polled every 30 s otherwise. docs/team.md holds the JSON schema. */
import { useEffect, useState } from "react";
import { LoadError } from "../components/LoadError";
import { Card } from "../components/primitives";
import { useT } from "../i18n";
import { usePageLayout } from "../mobile/layout";
import TeamPhone from "../mobile/pages/Team";
import { PostmanRow } from "../components/team/PostmanRow";
import { SessionCard } from "../components/team/SessionCard";
import { useTeam } from "../api/team";
import "../components/board/board.css";
import "../components/team/team.css";
import { formatAgo } from "../lib/time";

export const STALE_MS = 120_000;

/* CL-474: under 40rem (picked when the page opens, mobile/layout.ts) the phone view (src/mobile) shows the team; the desktop page below is unchanged. */
export default function TeamPage() {
  return usePageLayout() ? <TeamPhone /> : <DesktopTeam />;
}

function DesktopTeam() {
  const { t } = useT();
  const team = useTeam();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(id);
  }, []);
  const snapshot = team.data;
  const reported = snapshot !== undefined && snapshot.ts !== "";
  const age = reported ? now - new Date(snapshot.ts).getTime() : 0;
  const updated = reported ? formatAgo(t, snapshot.ts, { sentence: true, now }) : "";
  const quiet = reported ? formatAgo(t, snapshot.ts, { kind: "age", now }) : "";
  return (
    <main data-testid="page-team">
      <div className="page">
        <header className="page-header">
          <div>
            <h1 className="page-title">{t("team.title")}</h1>
            <p className="page-sub">{t("team.subtitle")}</p>
            <p className="hint" data-testid="team-context-limit">{t("team.contextLimit")}</p>
          </div>
          {reported ? (
            <p className="page-sub" data-testid="team-updated">
              {age < 60_000 ? t("team.updatedNow") : t("team.updated", { ago: updated })}
            </p>
          ) : null}
        </header>
        <PostmanRow />
        <LoadError query={team} what={t("team.loadError")} />
        {snapshot !== undefined && !reported ? <Card as="p" variant="state" className="team-note" role="status">{t("team.neverReported")}</Card> : null}
        {reported && age > STALE_MS ? (
          <Card as="p" variant="state" className="team-note" role="status" data-testid="team-stale">{t("team.stale", { ago: quiet })}</Card>
        ) : null}
        {reported && snapshot.sessions.length === 0 ? <Card as="p" variant="state">{t("team.empty")}</Card> : null}
        <div className="team-grid" data-testid="team-sessions">
          {(snapshot?.sessions ?? []).map((s) => (
            <SessionCard key={s.name} session={s} />
          ))}
        </div>
      </div>
    </main>
  );
}
