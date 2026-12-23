/* CL-861: the Scheduled page itself says that no new run can start (the owner's choice), on a desktop and on a phone. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";

const layout = { phone: false };
const answer = { zone: "UTC", schedulerUnavailable: true, paused: false, unanswered: [], tasks: [], proposals: [], settings: { enabled: true, version: 1, updatedBy: "owner", updatedAt: "t" } };
vi.mock("../../mobile/layout", async (original) => ({ ...(await original<typeof import("../../mobile/layout")>()), usePageLayout: () => layout.phone }));
vi.mock("../../state/session", () => ({ useSession: () => ({ isAdmin: false }) }));
vi.mock("../../components/Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));
vi.mock("../../components/board/ProjectHeader", () => ({ ProjectHeader: () => null, ProjectTabs: () => null }));
vi.mock("../../components/board/ArchivedProject", () => ({ useProjectState: () => ({ state: "active", archived: null, retry: () => undefined }), ArchivedBanner: () => null, ProjectLookupError: () => null }));
vi.mock("../../api/automations", () => ({ useAgentNames: () => (id: string) => id }));
vi.mock("@plugins/scheduled-tasks/web/askLead", () => ({ useAskLead: () => () => undefined }));
vi.mock("@plugins/scheduled-tasks/web/api", async (original) => {
  const write = () => ({ mutate: vi.fn(), isPending: false });
  return {
    ...(await original<typeof import("@plugins/scheduled-tasks/web/api")>()),
    useScheduledTasks: () => ({ isPending: false, isError: false, data: answer }),
    usePutScheduledSettings: write, usePutScheduledTask: write, useDeleteScheduledTask: write, useOpenScheduledProposal: write, useDeclineScheduledProposal: write,
  };
});

import { BuiltinPage } from "../builtinPages";

afterEach(cleanup);

test.each([["desktop", false], ["phone", true]])("the page says that no new run can start: %s", (_, phone) => {
  layout.phone = phone;
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { enabled: false } } })}><MemoryRouter initialEntries={["/p/acme-press/scheduled"]}><Routes><Route path="/p/:slug/scheduled" element={<BuiltinPage id="scheduled-tasks" page="list" />} /></Routes></MemoryRouter></QueryClientProvider>);
  expect(screen.getByTestId("scheduled-unavailable")).toHaveTextContent("No new runs will start");
});
