/* One milestone of the list (CL-37): a `li.row-split` with the `.row.row-milestone` link (state glyph, key, title, target date,
   progress, owner) and, after the link and never inside it, the row's Menu. The shapes are design/kit.css's. */
import { Link } from "react-router-dom";
import type { MilestoneCounts, MilestoneSummary, PrincipalRef } from "../../api/types";
import { useT } from "../../i18n";
import { Icon } from "../Icon";
import { Meter } from "../Meter";
import { MilestoneIcon, MiniIcon } from "../board/icons";
import { Chip, Menu, type MenuItem } from "../primitives";
import { isOverdue, milestonePagePath, progressText } from "./format";
import { formatDay } from "../../lib/time";
import { Time } from "../Time";
import { nameOrOff } from "../leadName";

/** The one `role="progressbar"`: the bar and the number beside it ("80% of 5"; an empty scope reads "0% of 0"). */
export function ProgressMeter({ counts, done, label, showText = true }: { counts: Pick<MilestoneCounts, "percent" | "scope">; done: boolean; label: string; showText?: boolean }) {
  const { t } = useT();
  const text = progressText(t, counts);
  return <Meter percent={counts.percent} label={label} text={text} done={done} showText={showText} />;
}

export function OwnerChip({ owner, off }: { owner: PrincipalRef; off?: boolean }) {
  const { t } = useT();
  return (
    <Chip.Person person={owner}>{nameOrOff(t, owner.displayName, off)}</Chip.Person>
  );
}

/** A past target date on an open milestone: "Overdue · 26 Sep". */
export function OverdueChip({ date }: { date: string }) {
  const { t } = useT();
  return (
    <Chip tone="warn" icon={<Icon name="alert" size="sm" />}>
      {t("milestones.overdue", { date: formatDay(date) })}
    </Chip>
  );
}

export function MilestoneRow({ m, counts, items, slug }: { m: MilestoneSummary; counts: MilestoneCounts; items: MenuItem[]; slug: string }) {
  const { t } = useT();
  const overdue = m.targetDate !== null && isOverdue(m);
  return (
    <li className="row-split" data-milestone={m.key} data-state={m.state}>
      <Link className="row row-milestone" to={milestonePagePath(slug, m.key)}>
        <MilestoneIcon state={m.state} />
        <span className="row-id">{m.key}</span>
        <span className="row-title">
          {m.title}
          <span className="sr-only">, {t(`milestone.state.${m.state}`)}</span>
        </span>
        {m.targetDate ? (
          overdue ? (
            <span className="row-hide-sm">
              <OverdueChip date={m.targetDate} />
            </span>
          ) : (
            <Chip className="row-hide-sm" icon={<MiniIcon name="calendar" size="sm" />}>
              <Time iso={m.targetDate} kind="day" />
            </Chip>
          )
        ) : (
          <span className="row-hide-sm" />
        )}
        <ProgressMeter counts={counts} done={m.state === "done"} label={t("milestones.progress.label", { key: m.key })} />
        <span className="row-hide-sm">{m.owner ? <OwnerChip owner={m.owner} off={m.ownerOff} /> : null}</span>
      </Link>
      <Menu
        trigger="more"
        name={t("milestones.row.actions", { key: m.key })}
        items={items}
      />
    </li>
  );
}
