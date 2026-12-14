/* The machine's check of a project's folders (CL-43 O7): what one folder shows. The read itself, `useProjectFolders` (GET /api/projects/{slug}/folders), is in api/projects.ts. */
import { ApiError } from "../../../api/client";

export type FolderProblem = "missing" | "not_directory" | "unreadable" | "symlink" | "not_owned" | "outside_roots";
export const FOLDER_PROBLEMS: readonly FolderProblem[] = ["missing", "not_directory", "unreadable", "symlink", "not_owned", "outside_roots"];
export type FolderState = "ok" | "problem" | "unchecked";

export interface ProjectFolder {
  role: "root" | "extra";
  path: string;
  state: FolderState;
  problem: FolderProblem | null;
  observedAt: string | null;
}
// ProjectFoldersResponse is generated from the contract (CL-610.2).
export type { ProjectFoldersResponse } from "../../../api/types";

/** What one folder shows: the chip and its words (for a problem its word, dynamic key `project.folderCheck.problem.<word>`), and the kit's
    checklist state and icon for its line (`done`, `failed`, `pending`: the states `.checklist-items` already has). */
export function checkChip(f: ProjectFolder): { chip: "ok" | "missing" | "unknown"; key: string; item: "done" | "failed" | "pending"; icon: "check" | "x" | "ring" } {
  if (f.state === "ok") return { chip: "ok", key: "project.folderCheck.ok", item: "done", icon: "check" };
  if (f.state === "problem" && f.problem) return { chip: "missing", key: `project.folderCheck.problem.${f.problem}`, item: "failed", icon: "x" };
  return { chip: "unknown", key: "chip.check.unchecked", item: "pending", icon: "ring" };
}

/** Only a 403 or a 401 is silent (a member, a lead without the admin scope, or no session is not shown the check); anything else that went wrong is said. */
export const folderReadSilent = (error: unknown): boolean => error instanceof ApiError && (error.status === 403 || error.status === 401);
