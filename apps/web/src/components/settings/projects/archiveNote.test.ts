/* CL-542: the confirm step of an archive names a running lead that leads other live projects, and says nothing else. */
import { describe, expect, it } from "vitest";
import type { ProjectOut, TeamSnapshot } from "../../../api/types";
import { archiveLeadNote } from "./archiveNote";

const project = (slug: string, lead = "loop-lead", archivedAt: string | null = null) => ({ slug, lead: { id: lead, kind: "agent", displayName: lead }, herdrSession: "main", archivedAt }) as unknown as ProjectOut;
const team = (running: boolean): TeamSnapshot => ({ v: 1, ts: "2026-10-26T10:00:00Z", sessions: [{ name: "main", agents: running ? [{ name: "loop-lead", status: "working", paneId: null, workspaceId: null, contextLine: null, lead: null }] : [] }] });

describe("the archive confirm step's lead note", () => {
  it("names a running lead of other live projects, counted without the archived ones", () => {
    const list = [project("a"), project("b"), project("c"), project("d", "loop-lead", "2026-10-01T00:00:00Z"), project("e", "someone")];
    expect(archiveLeadNote(list[0], list, team(true))).toEqual({ lead: "loop-lead", count: 2 });
  });
  it("says nothing when the lead is not running, leads nothing else, or the snapshot is not there", () => {
    const list = [project("a"), project("b")];
    expect(archiveLeadNote(list[0], list, team(false))).toBeNull();
    expect(archiveLeadNote(list[0], [list[0]], team(true))).toBeNull();
    expect(archiveLeadNote(list[0], list, undefined)).toBeNull();
  });
});
