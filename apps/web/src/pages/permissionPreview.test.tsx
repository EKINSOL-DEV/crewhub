import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { PermissionChange } from "../api/types";
import PermissionPreview from "./PermissionPreview";

const read = vi.fn();
vi.mock("../api/permissionPreview", async (orig) => ({ ...((await orig()) as object), readPermissionPreview: (...args: unknown[]) => read(...args) }));
afterEach(cleanup);

it("names a right and a move in words, and says may, may not or that it depends", async () => {
  const row = (id: string, name: string, more: Partial<PermissionChange> = {}): PermissionChange => ({ id, kind: "action", name, summary: `${name}, all of it`, more: false, rule: null, current: "allow", proposed: "deny", delta: "loss", conditional: false, retained: null, remainingDelta: null, ...more });
  const none = { gains: 0, losses: 0, conditional: 0, retained: 0, remainingLosses: 0 };
  const group = { actions: none, transitions: none };
  const move = { kind: "transition" as const, proposed: "conditional" as const };
  read.mockResolvedValue({ basis: "stored", state: "seeded", version: "v", agentWriteBoundary: "on", agentWriteBoundaryRevision: 1, retainAgentWork: false, withoutFirstVersion: [], fillingObstacles: [{ kind: "filled", unreadable: false, projects: [], changed: 0, disabled: 0, archived: 0 }], existing: group, planned: group, fresh: group,
    newActions: [{ id: "intake.ask", name: "Ask the requester", summary: "", more: false }],
    items: [{ project: "design", archived: false, principalId: "mira", enabled: true, plannedChanges: [], newChanges: [], changes: [row("ticket.close", "Close a ticket", { more: true }),
      row("move:done>review:plain:omitted:same", "Reopen a ticket", { ...move, rule: "move:done>review:open" }), row("create:planned", "Make a ticket", { ...move, rule: "create:planned" }), row("ready", "Mark as ready to put live", { ...move, rule: "ready" })] }] });
  render(<PermissionPreview />);
  fireEvent.click(screen.getByRole("button", { name: "Preview changes" }));
  const table = within(await screen.findByRole("table", { name: "Changes to existing permissions" }));
  const rows = table.getAllByRole("row").slice(1).map((line) => line.textContent);
  expect(rows[0]).toBe("Close a ticketClose a ticket, all of itMayMay not");
  expect(rows[1]).toMatch(/^Done to ReviewStatus move .*MayDepends on the situation$/);
  expect(rows[2]).toMatch(/^Make a ticket directly in Planned/);
  expect(rows[3]).toMatch(/^Mark as ready to put live/);
  expect(screen.getByText(/New, and not part of the comparison above: Ask the requester\./)).toBeInTheDocument();
});
