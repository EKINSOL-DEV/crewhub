/* CL-860: which EXISTING server routes a built-in plugin's pages may call. Core holds the list; another address or method is refused before it leaves the page. The server still decides who may do what:
   this list gives nobody a right. A page gets its own road from `useCore()`, never another plugin's. `:x` is one part of the address. */
import { api } from "../api/client";
import type { PluginApi } from "./sdk";

type Method = "GET" | "POST" | "PUT" | "DELETE";
type Road = readonly (readonly [Method, string])[];

const AUTOMATIONS = "/api/projects/:slug/automations";
const SCHEDULED = "/api/projects/:slug/scheduled-tasks";

export const CORE_ROADS = {
  automations: [
    ["GET", "/api/automations/schema"],
    ["GET", AUTOMATIONS],
    ["POST", AUTOMATIONS],
    ["PUT", `${AUTOMATIONS}/:id`],
    ["DELETE", `${AUTOMATIONS}/:id`],
    ["PUT", `${AUTOMATIONS}/settings`],
    ["GET", `${AUTOMATIONS}/layout`],
    ["PUT", `${AUTOMATIONS}/layout`],
    ["GET", `${AUTOMATIONS}/drafts`],
    ["POST", `${AUTOMATIONS}/drafts/install`],
    ["POST", `${AUTOMATIONS}/validate`],
    ["POST", `${AUTOMATIONS}/preview`],
    ["POST", `${AUTOMATIONS}/proposals/:id/open`],
    ["POST", `${AUTOMATIONS}/proposals/:id/decline`],
    ["GET", `${AUTOMATIONS}/recovery`],
    ["POST", `${AUTOMATIONS}/recovery/:sequence/dismiss`],
  ],
  "scheduled-tasks": [
    ["GET", SCHEDULED],
    ["POST", SCHEDULED],
    ["PUT", `${SCHEDULED}/:id`],
    ["DELETE", `${SCHEDULED}/:id`],
    ["GET", `${SCHEDULED}/:id/runs`],
    ["POST", `${SCHEDULED}/proposals/:id/open`],
    ["POST", `${SCHEDULED}/proposals/:id/decline`],
    ["PUT", `${SCHEDULED}-settings`],
  ],
  threads: [
    ["GET", "/api/threads"],
    ["GET", "/api/threads/:id"],
    ["POST", "/api/projects/:slug/threads"],
    ["POST", "/api/threads/:id/messages"],
    ["POST", "/api/threads/:id/read"],
    ["POST", "/api/threads/search"],
    ["POST", "/api/threads/:id/close"],
    ["POST", "/api/threads/:id/reopen"],
    ["POST", "/api/threads/:id/messages/:number/erase"],
    ["POST", "/api/threads/:id/title/erase"],
  ],
} as const satisfies Record<string, Road>;

export type BuiltinId = keyof typeof CORE_ROADS;

const fits = (pattern: string, path: string): boolean => {
  const want = pattern.split("/");
  const have = path.split("/");
  return want.length === have.length && want.every((part, i) => (part.startsWith(":") ? have[i] !== "" && have[i] !== "." && have[i] !== ".." : part === have[i]));
};

/** The api helper of one built-in: the app's own client on the addresses of its list. */
export function coreRoad(id: BuiltinId): PluginApi {
  const road: Road = CORE_ROADS[id];
  const checked = (method: Method, path: string): string => {
    const address = path.split("?")[0];
    if (!road.some(([m, pattern]) => m === method && fits(pattern, address))) throw new Error(`${id}: ${method} ${address} is not on this plugin's road`);
    return path;
  };
  return {
    get: async (path) => api.get(checked("GET", path)),
    post: async (path, body) => api.post(checked("POST", path), body),
    put: async (path, body) => api.put(checked("PUT", path), body),
    del: async (path) => api.del(checked("DELETE", path)),
  };
}
