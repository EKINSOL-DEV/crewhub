/* Project folders (CL-43): the format the API accepts, mirrored here so a bad path is said next to its field before the save.
   The API checks the format only (it runs in a container and does not see the host); whether a folder exists, is a directory, is
   the user's own and is not a symbolic link is checked on the host by `crewhub project show`.
   A folder: an absolute path of plain names (ASCII letters, digits and ._@+-, spaces inside a name only), no `.` or `..` part,
   no name starting with a hyphen, no trailing slash, at most 512 characters. */
export const FOLDER_MAX = 512;
export const EXTRA_FOLDERS_MAX = 10;
const PART = /^[A-Za-z0-9._@+](?:[A-Za-z0-9._@+ -]*[A-Za-z0-9._@+-])?$/;

export function folderOk(path: string): boolean {
  if (path.length < 2 || path.length > FOLDER_MAX || !path.startsWith("/")) return false;
  return path.slice(1).split("/").every((part) => PART.test(part) && part !== "." && part !== "..");
}

/** The textarea's lines as paths: one per line, blank lines dropped, the spaces around a line trimmed. */
export function parseFolders(text: string): string[] {
  return text.split("\n").map((line) => line.trim()).filter((line) => line !== "");
}

export type FolderProblem = "bad" | "duplicate" | "tooMany";

export function rootProblem(root: string): FolderProblem | null {
  return root === "" || folderOk(root) ? null : "bad";
}

/** What is wrong with the extra folders, given the root folder (both as typed). */
export function extraProblem(extra: string[], root: string): FolderProblem | null {
  if (extra.length > EXTRA_FOLDERS_MAX) return "tooMany";
  if (!extra.every(folderOk)) return "bad";
  if (new Set(extra).size !== extra.length || (root !== "" && extra.includes(root))) return "duplicate";
  return null;
}

/* CL-283: the server tells a human admin the home the agents' folders must lie in (`agentHome`, the value it validates with). What the web does with it is a HINT: the server is
   the one that refuses. Without it (an older server, a member) nothing here is used and the screens are as they were. */

/** "A usual place" for a project's folder: `<home>/Work/<slug>`; a slug not typed yet is the word `slug`. */
export function usualPlace(home: string, slug: string): string {
  return `${home}/Work/${slug.trim() === "" ? "slug" : slug.trim()}`;
}

/** A typed folder that is a well-formed absolute path but not the home or inside it. */
export function outsideHome(root: string, home: string | null | undefined): boolean {
  return !!home && root !== "" && folderOk(root) && root !== home && !root.startsWith(`${home}/`);
}

/** CL-341: the root folder field shows the suggested folder as its VALUE (editable) until the person types in it; once typed (even to clear it) their text stands. */
export function rootValue(root: string, touched: boolean, home: string | null, slug: string): string {
  return touched || !home ? root : usualPlace(home, slug);
}
