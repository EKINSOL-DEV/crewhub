/* CL-687 step 2: a thread's comments in the order the server sent them, as its ROOTS (a comment that is its own root) and the replies of each root (`byRoot`, keyed by the root's id). The ticket's thread and the report's thread group the same way. */
export function groupThread<C extends { id: string; rootId: string }>(comments: readonly C[]): { roots: C[]; byRoot: Map<string, C[]> } {
  const byRoot = new Map<string, C[]>();
  for (const c of comments) if (c.rootId !== c.id) byRoot.set(c.rootId, [...(byRoot.get(c.rootId) ?? []), c]);
  const roots = comments.filter((c) => c.rootId === c.id);
  return { roots, byRoot };
}
