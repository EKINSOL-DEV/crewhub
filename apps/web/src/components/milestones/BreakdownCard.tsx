/* The breakdown card (CL-37 M4b): the milestone's current scope per assignee or per label, one row each with a progress ring
   and "93% of 30" (kit.css `.breakdown-list`). The switch above it is the segmented Button: two toggles in a group, exactly
   one pressed. The rows come in the server's order: the biggest scope first, "No assignee" / "No label" last. A ticket
   counts under each of its labels, so the label rows can add up to more than the scope. */
import { useState, type CSSProperties, type ReactNode } from "react";
import type { AssigneeCounts, LabelCounts, MilestoneCounts, MilestoneProgressResponse } from "../../api/types";
import { useT } from "../../i18n";
import { Button, Card, Chip } from "../primitives";
import { Meter } from "../Meter";
import { progressText } from "./format";

type By = "assignees" | "labels";
const BY: readonly By[] = ["assignees", "labels"];
/* The strings of each view, spelled out: a key built from a value is not checked against the table. */
const NAME: Record<By, string> = { assignees: "breakdown.assignees", labels: "breakdown.labels" };
const LIST_NAME: Record<By, string> = { assignees: "breakdown.list.assignees", labels: "breakdown.list.labels" };

/** The ring and the number beside it: the one `role="progressbar"` of a row. */
function ProgressRing({ counts, label }: { counts: Pick<MilestoneCounts, "percent" | "scope">; label: string }) {
  const { t } = useT();
  const text = progressText(t, counts);
  return <Meter percent={counts.percent} label={label} text={text} shape="ring" />;
}

function Row({ id, name, counts, children }: { id: string; name: string; counts: MilestoneCounts; children: ReactNode }) {
  const { t } = useT();
  return (
    <li className="breakdown-row" data-breakdown={id}>
      {children}
      <ProgressRing counts={counts} label={t("breakdown.progress", { name })} />
    </li>
  );
}

function AssigneeRow({ row }: { row: AssigneeCounts }) {
  const { t } = useT();
  const name = row.assignee?.displayName ?? t("breakdown.noAssignee");
  return (
    <Row id={row.assignee?.id ?? "none"} name={name} counts={row}>
      {row.assignee ? <Chip.Person person={row.assignee} /> : <span className="muted text-sm">{name}</span>}
    </Row>
  );
}

function LabelRow({ row }: { row: LabelCounts }) {
  const { t } = useT();
  const name = row.label?.name ?? t("breakdown.noLabel");
  return (
    <Row id={row.label?.id ?? "none"} name={name} counts={row}>
      {row.label ? <Chip.Label tone={row.label.color}>{name}</Chip.Label> : <span className="muted text-sm">{name}</span>}
    </Row>
  );
}

export function BreakdownCard({ progress, failed }: { progress: MilestoneProgressResponse | undefined; failed: boolean }) {
  const { t } = useT();
  const [by, setBy] = useState<By>("assignees");
  const count = by === "assignees" ? progress?.byAssignee.length : progress?.byLabel.length;
  return (
    <Card aria-labelledby="breakdown-title" data-testid="breakdown-card">
      <Card.Header title={t("breakdown.title")} titleId="breakdown-title" />
      <Card.Body>
        <div className="stack" style={{ "--gap": "var(--space-3)" } as CSSProperties}>
          <div className="segmented" role="group" aria-label={t("breakdown.by")}>
            {BY.map((option) => (
              <Button key={option} size="sm" variant="segmented" pressed={by === option} onClick={() => setBy(option)}>
                {t(NAME[option])}
              </Button>
            ))}
          </div>
          {failed && !progress ? (
            <p className="muted text-sm" role="alert">
              {t("breakdown.loadError")}
            </p>
          ) : progress && count === 0 ? (
            <p className="muted text-sm" data-testid="breakdown-empty">
              {t("breakdown.empty")}
            </p>
          ) : progress ? (
            <ul className="breakdown-list" aria-label={t(LIST_NAME[by])} data-testid="breakdown-list">
              {by === "assignees"
                ? progress.byAssignee.map((row) => <AssigneeRow key={row.assignee?.id ?? ""} row={row} />)
                : progress.byLabel.map((row) => <LabelRow key={row.label?.id ?? ""} row={row} />)}
            </ul>
          ) : null}
        </div>
      </Card.Body>
    </Card>
  );
}
