/* CL-151: which ticket "Next in Review" goes to. `before` is the Review column as the page last saw it with the ticket still in it
   (the board's order); `live` is the column now. The next is the first remaining ticket that followed the closed one in `before`; when
   the closed one was last, the first remaining at the top. Nothing remaining is null (a quiet line, no button). */
export function nextInReview(before: readonly string[], closedId: string, live: readonly { id: string; key: string }[]): { id: string; key: string } | null {
  const remaining = live.filter((c) => c.id !== closedId);
  if (remaining.length === 0) return null;
  const at = before.indexOf(closedId);
  if (at >= 0) {
    const following = new Set(before.slice(at + 1));
    const next = remaining.find((c) => following.has(c.id));
    if (next) return next;
  }
  return remaining[0] ?? null;
}
