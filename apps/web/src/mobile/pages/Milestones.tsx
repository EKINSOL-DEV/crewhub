/* The project's milestones on a phone (CL-474 slice 9): the same rows as the board (state glyph, title, `key · target date · progress`) instead of the table-like list,
   each with a more button that opens its actions in a sheet (the desktop row menu: one rule in useMilestoneActions), a + in the app bar for New milestone (a sheet:
   the desktop's always-open form goes on a phone). The same hooks, the same feature switch and permissions as the desktop page. */
import { useCallback, useMemo, useState, type MouseEvent } from "react";
import { Link, useParams } from "react-router-dom";
import type { MilestoneSummary } from "../../api/types";
import { FeatureOff } from "../../components/board/FeatureOff";
import { LoadError } from "../../components/LoadError";
import { useProjectsAuthed } from "../../components/board/queries";
import { MilestoneIcon } from "../../components/board/icons";
import { EMPTY_COUNTS, isOverdue, milestonePagePath, noMilestonePath, progressText } from "../../components/milestones/format";
import { useMilestones, useMilestonesFeature, useMilestonesProgress } from "../../api/milestones";
import { useRetryProjectFeatures } from "../../api/projects";
import { useMilestoneActions } from "../../components/milestones/useMilestoneActions";
import { Icon } from "../../components/Icon";
import { Button } from "../../components/primitives";
import { ProjectNotFound } from "../../components/ProjectNotFound";
import { useT } from "../../i18n";
import { CardSheet, ChoiceList } from "../CardSheet";
import { NewMilestoneSheet } from "../NewMilestoneSheet";
import { Notice } from "../../components/Notice";
import { useProjectBar } from "../projectBar";
import "../phone.css";
import "./projectphone.css";
import "./projectpages.css";
import { NO_ACTION } from "../appbar";
import { formatDay } from "../../lib/time";
import { nameOrOff } from "../../components/leadName";

/* CL-610.10: while the project's settings are being read the page says "Loading…"; when that read failed it says so, alone, with a way to ask again (it showed both lines before). */
function FeatureState({ slug, feature }: { slug: string; feature: { enabled: boolean; ready: boolean; failed: boolean } }) {
  const { t } = useT();
  const retry = useRetryProjectFeatures(slug);
  if (feature.failed && !feature.enabled) return <Notice title={t("milestones.featureError.title")} text={t("milestones.featureError")} way={{ label: t("board.retry"), onClick: retry }} testId="milestones-feature-error" />;
  return feature.ready ? null : <p className="phone-empty">{t("milestones.loading")}</p>;
}

export default function MilestonesPhone() {
  const { t } = useT();
  const { slug = "" } = useParams();
  const projects = useProjectsAuthed();
  const feature = useMilestonesFeature(slug);
  const [archived, setArchived] = useState(false);
  const list = useMilestones(slug, archived, feature.enabled);
  const progress = useMilestonesProgress(slug, feature.enabled);
  const missing = projects.isSuccess && !projects.data.projects.some((p) => p.slug === slug);
  const rows: MilestoneSummary[] = list.data?.pages.flatMap((p) => p.milestones) ?? [];
  const ids = rows.map((r) => r.id);
  const counts = progress.data?.progress ?? {};
  const menuFor = useMilestoneActions(slug, ids);
  /* Which sheet: a row's actions, or New milestone; and the element that opened it (the sheet gives it the focus back). */
  const [sheet, setSheet] = useState<{ kind: "new" } | { kind: "row"; id: string } | null>(null);
  const [opener, setOpener] = useState<HTMLElement | null>(null);
  const openNew = useCallback((e: MouseEvent<HTMLElement>) => {
    setOpener(e.currentTarget);
    setSheet({ kind: "new" });
  }, []);
  /* The + is there only once the feature is on and the project is found (as the desktop shows the form only then); until then the bar has no last action. */
  const usable = feature.ready && feature.enabled && !missing;
  const plus = useMemo(() => <Button variant="primary" size="sm" iconOnly icon={<Icon name="plus" />} aria-label={t("milestones.new")} onClick={openNew} />, [t, openNew]);
  useProjectBar({ slug, current: "milestones", archived: null, search: "", end: usable ? plus : NO_ACTION });

  if (feature.ready && !feature.enabled)
    return (
      <main data-testid="page-milestones">
        <FeatureOff slug={slug} title={t("milestones.off.title")} text={t("milestones.off.text")} testId="milestones-off" />
      </main>
    );
  if (missing)
    return (
      <main data-testid="page-milestones">
        <ProjectNotFound />
      </main>
    );
  /* The open row is found by its id in the CURRENT list on every render: a reorder or a removal meanwhile never points the actions at another milestone; a row that is gone closes its sheet. */
  const rowAt = sheet?.kind === "row" ? rows.findIndex((m) => m.id === sheet.id) : -1;
  const rowSheet = rowAt >= 0 ? rows[rowAt] : undefined;
  if (sheet?.kind === "row" && !rowSheet) setSheet(null);
  const items = rowSheet ? menuFor(rowSheet, rowAt).flatMap((i) => ("label" in i && i.label ? [i] : [])) : [];
  return (
    <main data-testid="page-milestones">
      <div className="phone-page phone-project">
        <FeatureState slug={slug} feature={feature} />
        {feature.ready ? (
          <>
            <div className="segmented-scroll">
              <Button variant="segmented" pressed={archived} onClick={() => setArchived((a) => !a)}>{t("milestones.showArchived")}</Button>
            </div>
            <ul className="phone-list" aria-label={t("milestones.title")} data-testid="milestone-list">
              {rows.map((m) => {
                const c = counts[m.id] ?? EMPTY_COUNTS;
                const meta = [m.key, m.targetDate ? (m.state !== "done" && isOverdue(m) ? t("milestones.overdue", { date: formatDay(m.targetDate) }) : formatDay(m.targetDate)) : "", progressText(t, c), m.owner ? nameOrOff(t, m.owner.displayName, m.ownerOff) : ""].filter(Boolean).join(" · ");
                return (
                  <li key={m.id} className="phone-row" data-milestone={m.key} data-state={m.state}>
                    <Link className="row-stack" to={milestonePagePath(slug, m.key)}>
                      <MilestoneIcon state={m.state} />
                      <span className="row-stack-title">
                        {m.title}
                        <span className="sr-only">, {t(`milestone.state.${m.state}`)}</span>
                      </span>
                      <span className="row-stack-meta">{meta}</span>
                    </Link>
                    <Button variant="ghost" size="sm" iconOnly icon={<Icon name="more" />} aria-label={t("milestones.row.actions", { key: m.key })} aria-haspopup="dialog" onClick={(e) => { setOpener(e.currentTarget); setSheet({ kind: "row", id: m.id }); }} />
                  </li>
                );
              })}
              <li className="phone-row">
                <Link className="row-stack" to={noMilestonePath(slug)} data-testid="no-milestone">
                  <MilestoneIcon state="none" />
                  <span className="row-stack-title">{t("milestones.none")}</span>
                  <span className="row-stack-meta">{t("milestones.none.see")}</span>
                </Link>
              </li>
            </ul>
            <LoadError query={list} what={t("milestones.loadError")} />
            {list.isSuccess && rows.length === 0 ? <p className="phone-empty">{archived ? t("milestones.emptyArchived") : t("milestones.empty")}</p> : null}
            {list.hasNextPage ? (
              <div className="phone-more">
                <Button disabled={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>{t("milestones.more")}</Button>
              </div>
            ) : null}
          </>
        ) : null}
      </div>
      {sheet?.kind === "new" ? <NewMilestoneSheet slug={slug} opener={opener} onClose={() => setSheet(null)} /> : null}
      {rowSheet ? (
        <CardSheet title={rowSheet.title} opener={opener} onClose={() => setSheet(null)}>
          <ChoiceList
            title={rowSheet.title}
            choices={items.map((it, i) => ({ value: String(i), label: "label" in it ? it.label : "" }))}
            value=""
            onPick={(v) => {
              const item = items[Number(v)];
              setSheet(null);
              if ("onSelect" in item) item.onSelect?.();
            }}
          />
        </CardSheet>
      ) : null}
    </main>
  );
}
