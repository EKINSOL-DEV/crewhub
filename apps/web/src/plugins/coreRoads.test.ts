/* CL-860: a built-in plugin's page reaches the existing addresses of its own list, and nothing else. */
import { expect, it, vi } from "vitest";

const { get, put } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }));
vi.mock("../api/client", () => ({ api: { get, put, post: vi.fn(), del: vi.fn() } }));

import { coreRoad } from "./coreRoads";

it("calls the addresses of its list and refuses every other address or method before anything is sent", async () => {
  const core = coreRoad("automations");
  await core.get("/api/projects/acme/automations");
  await core.put("/api/projects/acme/automations/au_1", {});
  expect(get).toHaveBeenCalledTimes(1);
  expect(put).toHaveBeenCalledTimes(1);
  for (const path of ["/api/projects/acme/tickets", "/api/projects/acme/automations/au_1", "/api/projects/../automations", "/api/projects/acme/automations/../tickets", "/api/agents"]) await expect(core.get(path)).rejects.toThrow("not on this plugin's road");
  await expect(core.put("/api/projects/acme/automations", {})).rejects.toThrow("not on this plugin's road");
  await expect(coreRoad("scheduled-tasks").get("/api/projects/acme/automations")).rejects.toThrow("not on this plugin's road");
  expect(get).toHaveBeenCalledTimes(1);
  expect(put).toHaveBeenCalledTimes(1);
});
