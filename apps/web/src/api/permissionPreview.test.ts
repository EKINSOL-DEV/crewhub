import { afterEach, describe, expect, it, vi } from "vitest";
import { InconsistentPreviewError, readPermissionPreview, summarizePermissions } from "./permissionPreview";
import type { FillingObstacle, PermissionChange, PermissionPreviewItem, PermissionPreviewResponse } from "./types";

afterEach(() => vi.unstubAllGlobals());

const loss: PermissionChange = {
  id: "ticket.reopen", kind: "action", name: "Reopen a ticket", summary: "Reopen a ticket", more: false, rule: null, current: "conditional", proposed: "deny", delta: "loss",
  conditional: true, retained: "conditional", remainingDelta: "same",
};
const move: PermissionChange = { ...loss, id: "move:done>review:plain:omitted:same", kind: "transition", rule: "move:done>review:open" };
const planned: PermissionChange = {
  ...loss, id: "intake.admit", retained: "deny", remainingDelta: "loss",
};
const item: PermissionPreviewItem = {
  project: "alpha", archived: false, principalId: "member", enabled: true, roles: ["contributor"],
  changes: [loss, move], plannedChanges: [planned], newChanges: [],
};
const first: PermissionPreviewResponse = {
  state: "unseeded", basis: "mapping", retainAgentWork: true, verified: false, catalogueCeilingsOnly: true,
  agentWriteBoundary: "on", agentWriteBoundaryRevision: 4, version: "a".repeat(64),
  total: 2, nextOffset: 1, items: [item], newActions: [{ id: "intake.submit", name: "Ask for something", summary: "Ask for something", more: false }], withoutFirstVersion: [], fillingObstacles: [],
};
const filled: FillingObstacle = { kind: "filled", unreadable: false, projects: [], changed: 0, disabled: 0, archived: 0, sentences: [] };
const last: PermissionPreviewResponse = {
  ...first, nextOffset: null,
  items: [{ ...item, project: "beta", archived: true, principalId: "paused", enabled: false, changes: [], plannedChanges: [], newChanges: [] }],
};

function pages(...answers: unknown[]) {
  const calls: { url: string; init: RequestInit }[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    calls.push({ url, init });
    const body = answers.shift();
    return body instanceof Response ? body : Response.json(body);
  });
  return calls;
}

describe("owner permission comparison", () => {
  it("uses the same version and option until the last page, keeping actions and transitions separate", async () => {
    const { signal } = new AbortController();
    const calls = pages(first, last);
    const report = await readPermissionPreview(true, signal);
    expect(calls.map(({ init }) => JSON.parse(String(init.body)))).toEqual([
      { retainAgentWork: true, limit: 5 },
      { retainAgentWork: true, limit: 5, version: first.version, offset: 1 },
    ]);
    for (const { url, init } of calls) {
      expect(url).toBe("/api/permissions/preview");
      expect(init.method).toBe("POST");
      expect(init.credentials).toBe("same-origin");
      expect(init.signal).toBe(signal);
    }
    expect(report.items).toEqual([item, ...last.items]);
    expect(report).toMatchObject({
      catalogueCeilingsOnly: true, verified: false, total: 2, agentWriteBoundary: "on", agentWriteBoundaryRevision: 4,
    });
    expect(report).not.toHaveProperty("nextOffset");
    const kept = { gains: 0, losses: 1, conditional: 1, retained: 1, remainingLosses: 0 };
    expect(report.existing).toEqual({ actions: kept, transitions: kept });
    expect(report.planned.actions).toEqual({ ...kept, retained: 0, remainingLosses: 1 });
    expect(report.planned.transitions.losses).toBe(0);
    expect(summarizePermissions([report.items[1]]).existing.actions.losses).toBe(0);
  });

  it("counts each project separately, drops extra fields and keeps ordinary losses without a retention comparison", async () => {
    const changes = [
      { ...loss, retained: null, remainingDelta: null },
      { ...loss, id: "ticket.assign", current: "deny", proposed: "allow", delta: "gain", conditional: false, retained: null, remainingDelta: null },
    ];
    const row = { ...item, changes, plannedChanges: [], newChanges: [], standing: "extra" };
    pages({ ...first, state: "seeded", basis: "stored", retainAgentWork: false, fillingObstacles: [filled], nextOffset: null,
      items: [row, { ...row, project: "beta" }], extra: "unrelated" });
    const report = await readPermissionPreview(false, new AbortController().signal);
    expect(report.existing.actions).toEqual({ gains: 2, losses: 2, conditional: 2, retained: 0, remainingLosses: 2 });
    expect(report.items[0]).not.toHaveProperty("standing");
    expect(report).not.toHaveProperty("extra");
  });

  it("reports counts only after each validated page of an active stored policy", async () => {
    const active: PermissionPreviewResponse = {
      ...first, state: "active", basis: "stored", retainAgentWork: false, fillingObstacles: [filled], total: 6, nextOffset: 5,
      items: Array.from({ length: 5 }, (_, i) => ({
        ...item, principalId: `member-${i}`, changes: [{ ...loss, retained: null, remainingDelta: null }], plannedChanges: [], newChanges: [],
      })),
    };
    const calls = pages(active, { ...active, nextOffset: null, items: last.items });
    const progress = vi.fn();
    const report = await readPermissionPreview(false, new AbortController().signal, progress);
    expect(calls.map(({ init }) => JSON.parse(String(init.body)))).toEqual([
      { retainAgentWork: false, limit: 5 },
      { retainAgentWork: false, limit: 5, version: active.version, offset: 5 },
    ]);
    expect(progress.mock.calls).toEqual([[5, 6], [6, 6]]);
    expect(report.items).toEqual([...active.items, ...last.items]);
    expect(report.existing.actions.losses).toBe(5);
  });

  it.each([false, true])("rejects unchanged rows before reporting progress (retention %s)", async (retainAgentWork) => {
    const unchanged = {
      ...loss, proposed: loss.current, delta: "same",
      retained: retainAgentWork ? loss.current : null, remainingDelta: retainAgentWork ? "same" : null,
    };
    pages({ ...first, retainAgentWork, total: 1, nextOffset: null, items: [{ ...item, changes: [unchanged], plannedChanges: [], newChanges: [] }] });
    const progress = vi.fn();
    await expect(readPermissionPreview(retainAgentWork, new AbortController().signal, progress)).rejects.toBeInstanceOf(InconsistentPreviewError);
    expect(progress).not.toHaveBeenCalled();
  });

  it("keeps a row changed only by the retention alternative", async () => {
    const alternative = { ...loss, proposed: loss.current, delta: "same", retained: "allow", remainingDelta: "gain" };
    pages({ ...first, total: 1, nextOffset: null, items: [{ ...item, changes: [alternative], plannedChanges: [], newChanges: [] }] });
    const report = await readPermissionPreview(true, new AbortController().signal);
    expect(report.items[0].changes).toEqual([alternative]);
  });

  const plain = { retained: null, remainingDelta: null };
  const off = { ...item, project: "beta", archived: true, principalId: "paused", enabled: false, changes: [], plannedChanges: [], newChanges: [{ ...loss, id: "intake.submit", ...plain }] };
  const before = { ...first, retainAgentWork: false, items: [{ ...item, changes: [{ ...loss, ...plain }], plannedChanges: [] }] };

  it("reads to the end when an account that is off has changes before the first filling", async () => {
    pages(before, { ...before, nextOffset: null, items: [off] });
    const report = await readPermissionPreview(false, new AbortController().signal);
    expect(report.items).toEqual([...before.items, off]);
    expect(report.fresh.actions.losses).toBe(1);
  });

  it("refuses changes of an account that is off once the roles are filled in", async () => {
    const after = { ...before, state: "seeded", basis: "stored", fillingObstacles: [filled] };
    const still = { ...off, newChanges: [] };
    pages(after, { ...after, nextOffset: null, items: [still] }, after, { ...after, nextOffset: null, items: [off] });
    expect((await readPermissionPreview(false, new AbortController().signal)).items).toEqual([...before.items, still]);
    await expect(readPermissionPreview(false, new AbortController().signal)).rejects.toBeInstanceOf(InconsistentPreviewError);
  });

  it("refuses changes without an account", async () => {
    const nobody = { ...off, principalId: null, enabled: null, roles: [] };
    pages(before, { ...before, nextOffset: null, items: [{ ...nobody, newChanges: [] }] }, before, { ...before, nextOffset: null, items: [nobody] });
    expect((await readPermissionPreview(false, new AbortController().signal)).items).toHaveLength(2);
    await expect(readPermissionPreview(false, new AbortController().signal)).rejects.toBeInstanceOf(InconsistentPreviewError);
  });

  it("keeps a placeholder for a project with no subjects and allows an empty installation", async () => {
    const placeholder = { ...item, principalId: null, enabled: null, roles: [], changes: [], plannedChanges: [], newChanges: [] };
    pages({ ...first, total: 1, nextOffset: null, items: [placeholder] }, { ...first, total: 0, nextOffset: null, items: [] });
    expect((await readPermissionPreview(true, new AbortController().signal)).items).toEqual([placeholder]);
    expect((await readPermissionPreview(true, new AbortController().signal)).items).toEqual([]);
  });

  it.each([
    ["version", { version: "b".repeat(64) }],
    ["size", { total: 3 }],
    ["mode", { agentWriteBoundary: "log" }],
    ["revision", { agentWriteBoundaryRevision: 6 }],
    ["proposal", { retainAgentWork: false }],
    ["policy", { state: "active", basis: "stored" }],
    ["verification", { verified: true }],
    ["scope", { catalogueCeilingsOnly: false }],
    ["loop", { nextOffset: 1 }],
    ["gap", { nextOffset: 3 }],
    ["empty continuation", { items: [] }],
    ["duplicate principal in one project", { items: [item] }],
    ["changed project state", { items: [{ ...last.items[0], project: "alpha" }] }],
    ["changed account state", { items: [{ ...last.items[0], principalId: item.principalId }] }],
    ["missing alternative", { items: [{ ...item, project: "beta", changes: [{ ...loss, retained: null }] }] }],
    ["mislabeled loss", { items: [{ ...item, project: "beta", changes: [{ ...loss, delta: "gain" }] }] }],
    ["repeated change", { items: [{ ...item, project: "beta", changes: [loss, loss] }] }],
  ])("rejects an inconsistent result on the final page (%s)", async (_, mismatch) => {
    const calls = pages(first, { ...last, ...mismatch });
    const progress = vi.fn();
    await expect(readPermissionPreview(true, new AbortController().signal, progress)).rejects.toBeInstanceOf(InconsistentPreviewError);
    expect(calls).toHaveLength(2);
    expect(progress.mock.calls).toEqual([[1, 2]]);
  });

  it.each([null, { ...first, nextOffset: null }, { ...first, total: 0 }, { ...first, items: [] }])(
    "stops on an invalid first page before requesting another",
    async (bad) => {
      const calls = pages(bad);
      await expect(readPermissionPreview(true, new AbortController().signal)).rejects.toBeInstanceOf(InconsistentPreviewError);
      expect(calls).toHaveLength(1);
    },
  );

  it.each([[409, "stale"], [403, "owner_only"]])("propagates HTTP %i with no retry or partial result", async (status, code) => {
    const calls = pages(first, Response.json({ error: { code, message: "Unavailable" } }, { status }));
    await expect(readPermissionPreview(true, new AbortController().signal)).rejects.toMatchObject({ status, code });
    expect(calls).toHaveLength(2);
  });

  it("stops a cancelled read even if a response arrives after cancellation", async () => {
    const controller = new AbortController();
    const fetch = vi.fn(async () => {
      controller.abort();
      return Response.json(first);
    });
    vi.stubGlobal("fetch", fetch);
    await expect(readPermissionPreview(true, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    await expect(readPermissionPreview(true, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("discards the report if the final progress update cancels the comparison", async () => {
    const controller = new AbortController();
    pages(first, last);
    const read = readPermissionPreview(true, controller.signal, (loaded, total) => {
      if (loaded === total) controller.abort();
    });
    await expect(read).rejects.toMatchObject({ name: "AbortError" });
  });
});

it("keeps the projects without a first version apart from the counts, the same on every page", async () => {
  const { signal } = new AbortController();
  const seeded = { ...first, state: "seeded", basis: "stored", retainAgentWork: false, fillingObstacles: [filled], withoutFirstVersion: ["old-one"], items: [{ ...item, changes: [], plannedChanges: [] }] };
  const end = { ...seeded, items: last.items, nextOffset: null };
  pages(seeded, end);
  const report = await readPermissionPreview(false, signal);
  expect(report.withoutFirstVersion).toEqual(["old-one"]);
  expect(report.items.map((row) => row.project)).toEqual(["alpha", "beta"]);
  pages(seeded, { ...end, withoutFirstVersion: [] });
  await expect(readPermissionPreview(false, signal)).rejects.toBeInstanceOf(InconsistentPreviewError);
});

it("keeps what stands in the way of the first filling, and starts over when that changed between two pages", async () => {
  const intake: FillingObstacle = { ...filled, kind: "intake", projects: ["alpha"] };
  pages({ ...first, fillingObstacles: [intake] }, { ...last, fillingObstacles: [intake] });
  expect((await readPermissionPreview(true, new AbortController().signal)).fillingObstacles).toEqual([intake]);
  for (const other of [[], [{ ...intake, unreadable: true }], undefined, [{ ...intake, kind: "other" }], [filled], [{ ...filled, kind: "not_ready" }], [{ ...intake, sentences: ["x"] }]]) {
    pages({ ...first, fillingObstacles: [intake] }, { ...last, fillingObstacles: other });
    await expect(readPermissionPreview(true, new AbortController().signal)).rejects.toThrow(InconsistentPreviewError);
  }
});
