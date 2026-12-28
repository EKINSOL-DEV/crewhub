/* The page of an agent in no project says what it can do while the project roles are on. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { AgentDetailOut } from "../../api/types";

vi.mock("../../api/projects", async (orig) => ({ ...(await orig<object>()), useProjects: () => ({ data: { projects: [] } }) }));
vi.mock("../../api/agents", async (orig) => ({ ...(await orig<object>()), useAgentChanges: () => ({ data: [] }), useAgentWrite: () => ({ isPending: false }) }));
vi.mock("../../state/session", () => ({ useSession: () => ({ isAdmin: true, isOwner: false }) }));
import { Members } from "./Members";

afterEach(cleanup);
const web = { id: "p1", slug: "web", key: "WEB", name: "Web shop", archivedAt: null };

it.each<[string, object, number]>([
  ["an agent in no project", {}, 1],
  ["a bot that writes", { external: true }, 1],
  ["a member", { projects: { member: [web], lead: [] } }, 0],
  ["the lead of a project", { projects: { member: [], lead: [web] } }, 0],
  ["one that may write in every project", { isOperator: true }, 0],
  ["a bot that only reads", { external: true, reader: true }, 0],
  ["a viewer", { external: true, viewer: true }, 0],
  ["the shared key of the builders", { isBuilderReader: true }, 0],
])("in no project, and it writes: only then it is said (%s)", (_, more, n) => {
  const agent = { id: "helper", displayName: "Helper", projects: { member: [], lead: [] }, ...more } as unknown as AgentDetailOut;
  render(<QueryClientProvider client={new QueryClient()}><Members agent={agent} /></QueryClientProvider>);
  expect(screen.queryAllByText("While the project roles are on, this agent can write only where somebody let it in. The owner can add it to a project.")).toHaveLength(n);
});
