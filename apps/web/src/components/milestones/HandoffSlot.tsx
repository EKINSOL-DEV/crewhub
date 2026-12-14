/* The hand-off of a milestone page (CL-37 M7): the "Hand off" Button of the header with its dialog, and the Hand-offs card.
   The page gives this slot no props: the milestone is the one in the address, read through the page's own query. Handing
   off and undoing it are a person's (an agent's session has neither control and asks for no preview) and need an open
   milestone (planned or active, not archived) in a project that is not archived: M5's rules for both. An empty milestone has
   nothing to hand off and no button. The hand-offs that were made stay listed for everybody, on a closed milestone too. */
import { useState } from "react";
import { useParams } from "react-router-dom";
import { useT } from "../../i18n";
import { useSession } from "../../state/session";
import { Icon } from "../Icon";
import { useProjectsAuthed } from "../board/queries";
import { Button } from "../primitives";
import { useToast } from "../Toast";
import { isOpen } from "./format";
import { HandoffDialog } from "./HandoffDialog";
import { HandoffsCard } from "./HandoffsCard";
import { useMilestone, useMilestoneProgress, useMilestonesFeature } from "../../api/milestones";

export function HandoffSlot() {
  const { t } = useT();
  const { toast } = useToast();
  const { slug = "", ref = "" } = useParams();
  const feature = useMilestonesFeature(slug);
  const m = useMilestone(ref, feature.enabled).data?.milestone;
  const scope = useMilestoneProgress(ref, feature.enabled).data?.counts.scope ?? 0;
  /* Every opening is a fresh dialog: `opening` counts them and keys it. */
  const [opening, setOpening] = useState(0);
  const [open, setOpen] = useState(false);
  const human = useSession().principal?.kind === "user";
  const project = useProjectsAuthed().data?.projects.find((p) => p.slug === slug);
  if (!m) return null;
  /* A project that is not known (yet) counts as archived: no control before the page knows. */
  const writable = human && project !== undefined && !project.archivedAt && isOpen(m.state) && m.archivedAt === null;
  const canHandOff = writable && (scope > 0 || open);
  return (
    <>
      {canHandOff ? (
        <>
          <Button
            icon={<Icon name="arrow-right" size="sm" />}
            onClick={() => {
              setOpening((n) => n + 1);
              setOpen(true);
            }}
            data-testid="handoff-open"
          >
            {t("handoff.open")}
          </Button>
          <HandoffDialog
            key={opening}
            milestone={m}
            slug={slug}
            open={open}
            onClose={() => setOpen(false)}
            onDone={(h) => {
              setOpen(false);
              toast(t(h.count === 1 ? "handoff.done.one" : "handoff.done", { n: h.count, name: h.recipient.displayName }));
            }}
          />
        </>
      ) : null}
      <HandoffsCard milestone={m} slug={slug} canUndo={writable} />
    </>
  );
}
