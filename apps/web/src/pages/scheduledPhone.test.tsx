/* The Scheduled tab on a phone, for an admin whose project's lead the Chat can open: the page draws and then rests. Without that no link on it opens. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

const lead = { id: "cards-lead", displayName: "Cards lead", role: "lead", disabled: false };
const task = { id: "st_1", name: "Export check", agent: "cards-lead", state: "on", version: 1, scheduleText: "Every 12 hours", nextRunAt: null, schedule: { kind: "every_hours", n: 12 } };
const answers: Record<string, unknown> = {
  "/api/projects": { projects: [{ slug: "acme-cards", name: "Acme Cards", lead, counts: {} }] },
  "/api/projects/acme-cards/scheduled-tasks": { tasks: [task], proposals: [], settings: { enabled: true, version: 1 }, zone: "UTC", paused: false },
  "/api/agents": { agents: [lead] },
  "/api/features/global/bubbles": { feature: { key: "bubbles", value: true } },
};
vi.mock("../state/session", () => ({ useSession: () => ({ status: "authed", isAdmin: true, principal: { id: "alice" } }) }));
vi.mock("../api/client", async (real) => ({ ...(await real<typeof import("../api/client")>()), api: { get: async (path: string) => answers[path.split("?")[0]] ?? {} } }));

import { ToastProvider } from "../components/Toast";
import { AppBarProvider, useAppBarSpec } from "../mobile/appbar";
import { BuiltinContext } from "../plugins/builtinPage";
import ScheduledPage from "@plugins/scheduled-tasks/web/List";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
const drawn = vi.fn();
function Bar() {
  drawn();
  return <header>{useAppBarSpec()?.action}</header>;
}
const turns = async (n: number) => { for (let i = 0; i < n; i++) await new Promise((done) => setTimeout(done)); };

it("stops drawing once everything is there", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() }));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/p/acme-cards/scheduled"]}>
        <ToastProvider>
          <AppBarProvider>
            <Bar />
            <Routes><Route path="/p/:slug/scheduled" element={<BuiltinContext.Provider value="scheduled-tasks"><ScheduledPage /></BuiltinContext.Provider>} /></Routes>
          </AppBarProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await screen.findByText("Export check");
  expect((await screen.findByTestId("scheduled-new")).tagName).toBe("BUTTON"); // the + that asks the lead in the Chat
  await turns(3);
  drawn.mockClear();
  await turns(8);
  expect(drawn).not.toHaveBeenCalled(); // the bar and the page draw each other: a new + at every draw never ends
});
