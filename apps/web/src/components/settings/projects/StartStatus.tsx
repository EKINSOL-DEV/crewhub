/* CL-500: where a project that starts from a GitHub repo stands, in one line (docs/notes/cl500-start-from-repo.md §6.2): "The repo is not cloned yet", "Cloned: <branch> <head>", or the
   sentence of the word the computer reported, with how to try again. Read from GET /api/projects/{slug}/start; nothing here asks a computer, and nothing is shown for a project made without a repo.
   CL-529: the owner clicks "Clone now" and the computer that holds the folder does it; the line shows waiting, cloned or the error with Try again.
   Only primitives: Chip.Check for the state, Button for the click. */
import { useT } from "../../../i18n";
import { Button, Chip } from "../../primitives";
import { ApiError } from "../../../api/client";
import type { ProjectStartOut } from "../../../api/types";
import { useSession } from "../../../state/session";
import { useCloneNow, useProjectStart } from "../../../api/projects";

const SENTENCE_KEY: Record<string, string> = {
  not_empty: "project.start.not_empty",
  no_gh: "project.start.no_gh",
  not_signed_in: "project.start.not_signed_in",
  failed: "project.start.failed.sentence",
  timeout: "project.start.timeout",
  too_big: "project.start.too_big",
  unsafe_folder: "project.start.unsafe_folder",
  exists_not_folder: "project.start.exists_not_folder",
  no_folder: "project.start.no_folder",
};

/** The status for one start row, with the one click that clones it: "Clone now" (CL-529), run by the computer that holds the folder. */
export function StartLine({ start, slug, archived = false }: { start: ProjectStartOut; slug: string; archived?: boolean }) {
  const { t } = useT();
  const { isOwner } = useSession(); // only the owner clicks it (the server refuses anybody else); an archived project offers no action
  const clone = useCloneNow(slug);
  const repo = `${start.owner}/${start.repo}`;
  const waiting = start.clone === "waiting";
  const chip =
    start.state === "cloned"
      ? <Chip.Check state="ok">{t("project.start.cloned", { branch: start.branchDone ?? "", head: start.head ?? "" })}</Chip.Check>
      : waiting
        ? <Chip.Check state="unknown">{t("project.start.waiting")}</Chip.Check>
        : start.state === "pending"
          ? <Chip.Check state="unknown">{t("project.start.pending")}</Chip.Check>
          : <Chip.Check state="missing">{t(start.state === "stopped" ? "project.start.stopped" : "project.start.failed")}</Chip.Check>;
  const wordSentence = start.word && SENTENCE_KEY[start.word] ? t(SENTENCE_KEY[start.word], { folder: start.rootFolder ?? "" }) : null;
  const retry = start.state === "stopped" || start.state === "failed" || start.clone === "expired";
  const sentence = clone.error instanceof ApiError ? ((clone.error.detail as { reason?: string } | null)?.reason === "folders_only" ? t("project.start.foldersOnly") : clone.error.message) : start.clone === "expired" ? t("project.start.expired") : retry ? wordSentence : null;
  const open = start.state !== "cloned" && !waiting && isOwner && !archived; // pending, stopped or failed: the click clones it (again)
  return (
    <div className="wizard-group" data-testid="project-start" data-state={start.state} role="status">
      <span className="label">{t("project.start.label")}</span>
      <div className="chip-row">
        {chip}
        <span className="mono">{start.branch ? t("project.start.repoBranch", { repo, branch: start.branch }) : t("project.start.repo", { repo })}</span>
      </div>
      {sentence ? <p className="hint">{sentence}</p> : null}
      {open ? <div><Button variant="primary" disabled={clone.isPending} onClick={() => clone.mutate()}>{t(retry || clone.isError ? "project.start.tryAgain" : "project.start.cloneNow")}</Button></div> : null}
    </div>
  );
}

/** The same, read by itself (the General page, the wizard's last step). Nothing at all while it loads, for a project without a start, or when the read fails (an older server). */
export function StartStatus({ slug, archived = false }: { slug: string; archived?: boolean }) {
  const found = useProjectStart(slug);
  const start = found.data?.start;
  return start ? <StartLine start={start} slug={slug} archived={archived} /> : null;
}
