/* The insights of a milestone page (CL-37 M4b): the burn-up card and the breakdown card. The page gives this slot no props:
   the milestone is the one in the address, read through the page's own queries (same keys, so nothing is fetched twice). */
import { useParams } from "react-router-dom";
import { BreakdownCard } from "./BreakdownCard";
import { BurnupCard } from "./BurnupCard";
import { useBurnup, useMilestone, useMilestoneProgress, useMilestonesFeature } from "../../api/milestones";

export function Insights() {
  const { slug = "", ref = "" } = useParams();
  const feature = useMilestonesFeature(slug);
  const milestone = useMilestone(ref, feature.enabled).data?.milestone;
  const progress = useMilestoneProgress(ref, feature.enabled);
  const burnup = useBurnup(ref, feature.enabled);
  if (!milestone) return null;
  return (
    <>
      <BurnupCard milestoneKey={milestone.key} data={burnup.data} loading={burnup.isPending} failed={burnup.isError} />
      <BreakdownCard progress={progress.data} failed={progress.isError} />
    </>
  );
}
