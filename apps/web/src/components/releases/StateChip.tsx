/* The state of a release as a chip in the kit's tones: draft (backlog), publish requested (review), published (done);
   a deleted release is the plain chip. No variant of its own. */
import type { Status } from "../../api/types";
import { useT } from "../../i18n";
import { Chip } from "../primitives";
import { releaseStateKey } from "./format";

const TONE: Record<"draft" | "requested" | "published", Status> = { draft: "backlog", requested: "review", published: "done" };

export function ReleaseStateChip({ release }: { release: Parameters<typeof releaseStateKey>[0] }) {
  const { t } = useT();
  const key = releaseStateKey(release);
  const label = t(`releases.state.${key}`);
  return key === "deleted" ? <Chip data-state="deleted">{label}</Chip> : <Chip.Status value={TONE[key]} label={label} />;
}
