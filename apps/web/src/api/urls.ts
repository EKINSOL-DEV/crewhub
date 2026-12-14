/* Adds a query string (`a=1&b=2`, no leading `?`) to a path that may already have one. */
export const withQuery = (path: string, qs: string) => (qs ? `${path}${path.includes("?") ? "&" : "?"}${qs}` : path);
