/* Small formatting helpers for the ticket page. */

export function fmtSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
}

/* Only these URL schemes ever reach an href (the server enforces the same for Markdown input). */
export const safeHref = (href: unknown): string | null =>
  typeof href === "string" && /^(https?:\/\/|mailto:)/i.test(href) ? href : null;

export const ATTACHMENT_SRC = /^\/api\/attachments\/at_[0-9A-Z]{12}\/raw$/;
