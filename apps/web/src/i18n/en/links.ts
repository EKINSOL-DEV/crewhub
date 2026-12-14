/* Link chips. `link.type.<id>` lives in enums.ts (it is one of the dynamic server enums). */
const links: Record<string, string> = {
  "link.status.open": "Open",
  "link.status.merged": "Merged",
  "link.status.closed": "Closed",
  "link.titleUnavailable": "The title could not be loaded",
};

export default links;
