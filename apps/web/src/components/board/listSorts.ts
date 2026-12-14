/* The columns the server sorts the List by (shared by the desktop table and the phone list) (a cursor-paged table: the server sorts, never the loaded page). Labels have no order. */
export const LIST_SORTS = ["priority", "key", "title", "status", "assignee", "updated"] as const;
