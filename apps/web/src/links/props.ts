import type { LinkOut, LinkTypeOut } from "../api/types";

export interface LinkChipProps {
  /** `url`, `title`, `status` and `fetchError` are optional so a card's `{type, ref, title, status}` fits. */
  link: Pick<LinkOut, "type" | "ref"> &
    Partial<Pick<LinkOut, "url" | "title" | "status" | "fetchError">>;
  /** The served link types (`useLinkTypes().data`); unknown or missing types fall back to a plain link. */
  types: LinkTypeOut[] | undefined;
}
