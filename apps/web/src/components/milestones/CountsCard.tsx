/* The counts card (CL-37): the percent and what it counts, the bar, and scope / in flight / completed / prepared. */
import type { CSSProperties } from "react";
import type { Milestone, MilestoneCounts } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card } from "../primitives";
import { isOpen } from "./format";
import { ProgressMeter } from "./MilestoneRow";

export function CountsCard({ milestone: m, counts, onDone, busy }: { milestone: Milestone; counts: MilestoneCounts; onDone?: () => void; busy?: boolean }) {
  const { t } = useT();
  /* At 100 % the page suggests "Mark done"; it is never automatic. */
  const suggest = onDone && isOpen(m.state) && m.archivedAt === null && counts.scope > 0 && counts.percent === 100;
  return (
    <Card aria-labelledby="counts-title" data-testid="counts-card">
      <Card.Header title={t("milestones.counts.title")} titleId="counts-title" />
      <Card.Body>
        <div className="stack" style={{ "--gap": "var(--space-3)" } as CSSProperties}>
          <div className="stat-lead">
            <span className="stat-big" data-testid="counts-percent">
              {counts.percent}%
            </span>
            <span className="progress-text">{t("milestones.counts.of", { completed: counts.completed, scope: counts.scope })}</span>
          </div>
          <ProgressMeter counts={counts} done={m.state === "done"} label={t("milestones.progress.label", { key: m.key })} showText={false} />
          <dl className="stat-list">
            <div>
              <dt>{t("milestones.counts.scope")}</dt>
              <dd data-testid="counts-scope">{counts.scope}</dd>
            </div>
            <div>
              <dt>{t("milestones.counts.inFlight")}</dt>
              <dd data-testid="counts-inflight">{counts.inFlight}</dd>
            </div>
            <div>
              <dt>{t("milestones.counts.completed")}</dt>
              <dd data-testid="counts-completed">{counts.completed}</dd>
            </div>
            <div>
              <dt>{t("milestones.counts.prepared")}</dt>
              <dd data-testid="counts-prepared">{counts.held}</dd>
            </div>
            {counts.rejected ? (
              <div>
                <dt>{t("milestones.counts.rejected")}</dt>
                <dd data-testid="counts-rejected">{counts.rejected}</dd>
              </div>
            ) : null}
          </dl>
          {suggest ? (
            <div className="milestone-suggest" data-testid="suggest-done">
              <span className="muted">{t("milestones.counts.allDone")}</span>
              <Button size="sm" disabled={busy} onClick={onDone}>
                {t("milestones.action.done")}
              </Button>
            </div>
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}
