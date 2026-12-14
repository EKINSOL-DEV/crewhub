/* The subtask progress: the kit's `.progress-meter` (the one role="progressbar") with "2 of 5 done" beside the bar. Card header and
   board rows share it. */
import type { SubtaskCounts } from "../../api/types";
import { useT } from "../../i18n";
import { Meter } from "../Meter";
import { percentOf } from "./subtasks";

export function SubtaskMeter({ counts, showBar = true }: { counts: SubtaskCounts; showBar?: boolean }) {
  const { t } = useT();
  const percent = percentOf(counts);
  const text = t("subtasks.count", { done: counts.done, total: counts.total });
  return <Meter percent={percent} label={t("subtasks.progress")} text={text} shape={showBar ? "bar" : "none"} data-testid="subtask-meter" />;
}
