/* CL-959: the page says that the lead of a project, or the owner of a milestone, is switched off. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("../api/client", async (orig) => ({ ...((await orig()) as object), api: { get: vi.fn(() => new Promise(() => {})) } }));
vi.mock("../state/session", () => ({ useSession: () => ({ isAdmin: true, status: "authed", principal: { id: "ada" } }) }));
vi.mock("./Toast", () => ({ useToast: () => ({ toast: vi.fn(), toastError: vi.fn() }) }));

import type { Milestone, MilestoneCounts, ProjectOut } from "../api/types";
import { invalidationsFor } from "../state/events";
import type { Envelope } from "../api/types";
import { ArchivedBanner } from "./board/ArchivedProject";
import { MilestoneHeader } from "./milestones/MilestoneHeader";
import { MilestoneRow } from "./milestones/MilestoneRow";
import { LeadSession } from "./settings/projects/LeadSession";

afterEach(cleanup);
const page = (node: ReactNode) => render(<MemoryRouter><QueryClientProvider client={new QueryClient()}>{node}</QueryClientProvider></MemoryRouter>).container;
const project = (leadOff: boolean) => ({
  id: "p", slug: "alpha", key: "ALP", name: "Alpha", revision: 1, herdrSession: null, archivedAt: "2026-12-01T00:00:00Z", archivedBy: null, leadOff,
  lead: { id: "web-lead", kind: "agent", displayName: "Web" }, effectiveRoute: { agent: "web-lead", session: null, source: null },
}) as unknown as ProjectOut;
const SAID = "Web is switched off. Nobody leads this project now.";

it.each([true, false])("the settings and the page of an archived project say it, also before opening it (off: %s)", (off) => {
  const settings = page(<LeadSession project={project(off)} readOnly={false} />);
  expect(settings.textContent?.includes(SAID)).toBe(off);
  cleanup();
  const banner = page(<ArchivedBanner project={project(off)} />);
  expect(banner.textContent?.includes(SAID)).toBe(off);
  fireEvent.click(screen.getByTestId("project-restore"));
  expect(screen.getByText(/^Restore Alpha\?/).textContent).toBe(off ? `Restore Alpha? ${SAID}` : "Restore Alpha?");
});

it.each([true, false])("a milestone keeps the name of its owner and says it (off: %s)", (ownerOff) => {
  const m = {
    id: "ms", key: "ALP-M1", title: "First", state: "active", targetDate: null, archivedAt: null, revision: 1,
    owner: { id: "kim", kind: "user", displayName: "Kim" }, ownerOff,
  } as unknown as Milestone;
  const counts = { percent: 0, scope: 0, completed: 0 } as unknown as MilestoneCounts;
  const head = page(<MilestoneHeader milestone={m} counts={counts} slug="alpha" />);
  expect(screen.getByTestId("owner-menu").textContent).toContain(ownerOff ? "Kim (switched off)" : "Kim");
  expect(head.textContent?.includes("The account of Kim is switched off.")).toBe(ownerOff);
  cleanup();
  expect(page(<MilestoneRow m={m} counts={counts} items={[]} slug="alpha" />).textContent?.includes("Kim (switched off)")).toBe(ownerOff);
});

it("an agent that is switched off refreshes the projects and the milestones", () => {
  const roots = invalidationsFor({ type: "agent.updated", payload: {} } as unknown as Envelope).map((key) => key[0]);
  expect(roots).toEqual(expect.arrayContaining(["projects", "milestones"]));
});
