/* From the features page, with the real dialog: the owner sees a refusal that the server kept. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { BoundaryListResponse, GlobalFeatureResponse } from "../../api/types";

const get = vi.fn();
const post = vi.fn();
vi.mock("../../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: (url: string) => get(url), post: (url: string, body: unknown) => post(url, body) } }));
vi.mock("../Toast", () => ({ useToast: () => ({ toast: vi.fn() }) }));
vi.mock("../../state/session", () => ({ useSession: () => ({ isOwner: true, isAdmin: true, status: "authed", principal: null, error: null }) }));

import SettingsFeaturesPage from "../../pages/SettingsFeatures";

// The day these lists were read: a date of another year is shown with its year. Only the date stands still, timers go on.
beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-23T10:00:00.000Z") }); });
afterEach(() => { cleanup(); vi.resetAllMocks(); vi.useRealTimers(); });

it("shows a kept refusal: which agent, in which project, how often and when", async () => {
  const setting: GlobalFeatureResponse = { held: "roles", feature: { key: "agent_write_boundary", label: "", type: "enum", value: "log", default: "log", options: ["off", "log", "on"], revision: 2, updatedAt: null, updatedBy: null } };
  const refused = { agentId: "paper-helper", agentName: "Paper helper", projectSlug: "ink", projectName: "Ink", refusals: 2, last: "2026-12-21T10:00:00.000Z", canJoin: true };
  const list: BoundaryListResponse = { since: "2026-10-24T10:00:00.000Z", until: "2026-12-23T10:00:00.000Z", days: 60, mark: "a".repeat(64), rows: [], apart: [], refused: { since: "2026-12-19T10:00:00.000Z", rows: [refused], more: 0, complete: true } };
  get.mockImplementation((url: string) => (url.endsWith("agent_write_boundary") ? Promise.resolve(setting) : new Promise(() => undefined)));
  post.mockResolvedValue(list);
  render(<QueryClientProvider client={new QueryClient()}><SettingsFeaturesPage /></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Show what it refused" }));
  const part = await screen.findByTestId("boundary-refused");
  for (const text of ["Refused since 19 Dec", "paper-helper (Paper helper) in Ink", "2 writes refused. Last on 21 Dec."]) expect(part).toHaveTextContent(text);
  expect(part).not.toHaveTextContent("Nothing was refused.");
  expect(post.mock.calls).toEqual([["/api/write-boundary/before-on", {}]]);
});
