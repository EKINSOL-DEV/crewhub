/* The columns the server sorts the Releases by (shared by the desktop table and the phone list) (cursor-paged: the server sorts). State and App note have no order. */
export const RELEASE_SORTS = ["release", "title", "tickets", "published", "tag"] as const;
