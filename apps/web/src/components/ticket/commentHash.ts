/* `#c-<commentId>` deep links: the fragment is user-controlled, so decode it without throwing and accept only real ids. */
export const COMMENT_ID = /^cm_[0-9A-Z]{12}$/;

/** The text after `#c-` (percent-decoded when valid, raw otherwise), or null when the hash is not a comment link. */
export function commentFromHash(hash: string): string | null {
  if (!hash.startsWith("#c-")) return null;
  const raw = hash.slice(3);
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}
