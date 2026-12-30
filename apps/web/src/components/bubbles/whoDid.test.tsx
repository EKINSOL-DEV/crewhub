/* CL-949: the histories of a project, a ticket and an agent name an agent by its fixed name first; the server says which shown name goes with a line. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";
import type { AgentDetailOut, HistoryItem, ProjectHistoryItem, Ticket } from "../../api/types";

const state = vi.hoisted(() => ({ project: [] as unknown[], change: {}, latest: {} }));
vi.mock("../../api/tickets", async (orig) => ({ ...(await orig<object>()), useLatestActivity: () => ({ latest: { kind: "history", item: state.latest } }) }));
vi.mock("../../api/projects", async (orig) => ({ ...(await orig<object>()), useProjects: () => ({ data: { projects: [] } }), useProjectHistory: () => ({ isSuccess: true, data: { pages: [{ items: state.project }] } }) }));
vi.mock("../../api/principals", () => ({ usePrincipals: () => ({ data: { principals: [{ id: "p1", displayName: "A person" }] } }) }));
vi.mock("../../api/agents", async (orig) => ({ ...(await orig<object>()), useAgentChanges: () => ({ data: [state.change] }), useAgentWrite: () => ({ isPending: false }) }));
vi.mock("../../state/session", () => ({ useSession: () => ({ isAdmin: true, isOwner: false }) }));
import { Members } from "../agents/Members";
import { History } from "../settings/projects/History";
import { HistoryLine } from "../ticket/History";
import { LatestStrip } from "../ticket/LatestStrip";

afterEach(cleanup);
const ts = "2026-01-01T00:00:00Z";

it.each([
  ["agent", "web-lead", "CrewHub lead", null, "web-lead (CrewHub lead)"],
  ["agent", "web-lead", "web-lead", null, "web-lead"],
  ["agent", "old-lead", "old-lead", "new-lead", "old-lead, now new-lead"],
  ["user", "p1", "A person", null, "A person"],
] as const)("%s %s with the name %s and now %s reads the same in the three histories", (kind, id, displayName, now, said) => {
  const actor = { kind, id, displayName, now };
  state.project = [{ seq: 1, ts, actor, type: "project.updated", changed: ["leadId"], old: { leadId: null }, new: { leadId: id }, leads: kind === "agent" ? { [id]: actor } : {} } satisfies ProjectHistoryItem];
  state.change = { id: 1, at: ts, actorId: id, actorName: displayName, actorKind: kind, actorNow: now, action: "membership.add", outcome: "added", project: "alpha" };
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { enabled: false } } })}><MemoryRouter>
      <History slug="alpha" />
      <HistoryLine item={{ actor, field: "title", old: "a", new: "b", ts, fromOutside: false } satisfies HistoryItem} />
      <Members agent={{ id: "x", displayName: "x", projects: { member: [], lead: [] } } as unknown as AgentDetailOut} />
    </MemoryRouter></QueryClientProvider>,
  );
  const line = screen.getByTestId("project-history-item");
  expect(line.textContent).toContain(`${said} `);
  expect(line.querySelector(".history-changes")?.textContent).toContain(said);
  expect(screen.getByTestId("history-item").querySelector("strong")?.textContent).toBe(said);
  for (const face of document.querySelectorAll(".event-line .avatar")) expect(face.textContent).toBe((kind === "agent" ? id : displayName)[0]);
  expect(document.querySelectorAll(".event-line .avatar")).toHaveLength(2);
  expect(screen.getByTestId("agent-last-change").textContent).toContain(`: ${said} added`);
});

it.each([
  ["agent", "web-lead", "A very long shown name", null, "web-lead"],
  ["agent", "old-lead", "A very long shown name", "new-lead", "old-lead, now new-lead"],
  ["user", "p1", "A person", null, "A person"],
] as const)("the one line of a phone keeps room for what was done: %s %s", (kind, id, displayName, now, said) => {
  state.latest = { actor: { kind, id, displayName, now }, field: "title", old: "a", new: "b", ts, fromOutside: false } satisfies HistoryItem;
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { enabled: false } } })}><LatestStrip dock ticketRef="AL-1" ticket={{ id: "t1", key: "AL-1", status: "planned", commentCount: 0 } as unknown as Ticket} onShowAll={() => undefined} onJumpNewest={() => undefined} /></QueryClientProvider>);
  expect(screen.getByTestId("latest-history").querySelector("strong")?.textContent).toBe(said);
});
