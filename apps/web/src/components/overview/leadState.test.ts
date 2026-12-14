/* CL-535: Overview's lead state is looked up by (the project's session, the lead's name), never by the name alone. */
import { describe, expect, it } from "vitest";
import type { TeamSnapshot } from "../../api/types";
import { leadState } from "./leadState";

const agent = (name: string, status: string) => ({ name, status, paneId: null, workspaceId: null, contextLine: null, lead: null });
const team = (sessions: Record<string, ReturnType<typeof agent>[]>): TeamSnapshot => ({ v: 1, ts: "2026-10-26T10:00:00Z", sessions: Object.entries(sessions).map(([name, agents]) => ({ name, agents })) });

describe("the lead's state on Overview", () => {
  it("is the lead of the project's own session, not another session's agent of the same name", () => {
    const snap = team({ other: [agent("cw-lead", "blocked")], default: [agent("cw-lead", "working")] });
    expect(leadState(snap, "default", "cw-lead")).toEqual({ kind: "agent", status: "working" });
    expect(leadState(team({ other: [agent("cw-lead", "blocked")] }), "default", "cw-lead")).toEqual({ kind: "gone" });
  });
  it("shows no state when the session is unknown, the snapshot is not there, or the session holds the name twice", () => {
    const snap = team({ default: [agent("cw-lead", "working")] });
    expect(leadState(snap, null, "cw-lead")).toEqual({ kind: "unknown" });
    expect(leadState(undefined, "default", "cw-lead")).toEqual({ kind: "unknown" });
    expect(leadState(team({ default: [agent("cw-lead", "working"), agent("cw-lead", "idle")] }), "default", "cw-lead")).toEqual({ kind: "unknown" });
  });
});
