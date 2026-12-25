import { request } from "./client";
import type { FillingObstacle, PermissionChange, PermissionPreviewItem, PermissionPreviewRequest, PermissionPreviewResponse } from "./types";

export interface ChangeCounts {
  gains: number;
  losses: number;
  conditional: number;
  retained: number;
  remainingLosses: number;
}

type Group = { actions: ChangeCounts; transitions: ChangeCounts };
/** `fresh`: actions the project roles decide from their first day, with no old rule to compare. */
type Summary = { existing: Group; planned: Group; fresh: Group };
export type PermissionReport = Omit<PermissionPreviewResponse, "nextOffset"> & Summary;

function counts(): ChangeCounts {
  return { gains: 0, losses: 0, conditional: 0, retained: 0, remainingLosses: 0 };
}

/** Count a change once per project and principal. Several transitions can depend on one action. */
export function summarizePermissions(items: readonly PermissionPreviewItem[]): Summary {
  const existing = { actions: counts(), transitions: counts() };
  const planned = { actions: counts(), transitions: counts() };
  const fresh = { actions: counts(), transitions: counts() };
  function add(group: Group, changes: PermissionChange[]) {
    for (const change of changes) {
      const row = change.kind === "action" ? group.actions : group.transitions;
      if (change.delta === "gain") row.gains++;
      if (change.delta === "loss") row.losses++;
      if (change.conditional) row.conditional++;
      if (change.delta === "loss" && change.remainingDelta === "same") row.retained++;
      if ((change.remainingDelta ?? change.delta) === "loss") row.remainingLosses++;
    }
  }
  for (const item of items) {
    add(existing, item.changes);
    add(planned, item.plannedChanges);
    add(fresh, item.newChanges);
  }
  return { existing, planned, fresh };
}

export class InconsistentPreviewError extends Error {}

function check(valid: boolean): asserts valid {
  if (!valid) throw new InconsistentPreviewError();
}

const outcomes = ["deny", "conditional", "allow"];
function direction(before: PermissionChange["current"], after: PermissionChange["proposed"]) {
  const delta = outcomes.indexOf(after) - outcomes.indexOf(before);
  return delta > 0 ? "gain" : delta < 0 ? "loss" : "same";
}

function checkedItem(item: PermissionPreviewItem, compare: boolean, unseeded: boolean): PermissionPreviewItem {
  check(item !== null && typeof item === "object");
  const { project, archived, principalId, enabled, roles } = item;
  check(typeof project === "string" && project.length > 0 && typeof archived === "boolean");
  check(principalId === null ? enabled === null : typeof principalId === "string" && principalId.length > 0 && typeof enabled === "boolean");
  check(Array.isArray(roles) && roles.every((role) => typeof role === "string" && role.length > 0) && (principalId !== null || roles.length === 0));
  // Before the first filling an account that is off is compared as if it were on: what it would miss when it comes back shows now.
  const compared = enabled === true || (enabled === false && unseeded);
  const seen = new Set<string>();
  function changes(rows: PermissionChange[]): PermissionChange[] {
    check(Array.isArray(rows) && (compared || rows.length === 0));
    return rows.map((row) => {
      check(row !== null && typeof row === "object");
      const { id, kind, name, summary, more, rule, current, proposed, delta, conditional, retained, remainingDelta } = row;
      check((kind === "action" || kind === "transition") && typeof id === "string" && id.length > 0);
      check(typeof name === "string" && name.length > 0 && typeof summary === "string" && typeof more === "boolean" && (rule === null || typeof rule === "string"));
      const key = kind + ":" + id;
      check(!seen.has(key));
      seen.add(key);
      check(outcomes.includes(current) && outcomes.includes(proposed) && delta === direction(current, proposed));
      if (compare) {
        check(retained !== null && outcomes.includes(retained) && remainingDelta === direction(current, retained));
      } else {
        check(retained === null && remainingDelta === null);
      }
      check(delta !== "same" || (remainingDelta ?? delta) !== "same");
      check(conditional === [current, proposed, retained].includes("conditional"));
      return { id, kind, name, summary, more, rule, current, proposed, delta, conditional, retained, remainingDelta };
    });
  }
  return { project, archived, principalId, enabled, roles, changes: changes(item.changes), plannedChanges: changes(item.plannedChanges), newChanges: changes(item.newChanges) };
}

const obstacleKinds = ["frozen", "filled", "not_ready", "switch", "intake", "record", "mapping", "rights"];

function isObstacle(value: FillingObstacle): boolean {
  return value !== null && typeof value === "object" && obstacleKinds.includes(value.kind) && typeof value.unreadable === "boolean"
    && Array.isArray(value.projects) && value.projects.every((slug) => typeof slug === "string" && slug.length > 0)
    && Array.isArray(value.sentences) && value.sentences.every((line) => typeof line === "string" && line.length > 0) && (value.kind === "not_ready") === value.sentences.length > 0
    && [value.changed, value.disabled, value.archived].every((n) => Number.isSafeInteger(n) && n >= 0);
}

const limit = 5;

/** Resolve only a complete comparison. The caller must start over after a stale or interrupted read. */
export async function readPermissionPreview(
  retainAgentWork: boolean,
  signal: AbortSignal,
  onProgress?: (loaded: number, total: number) => void,
): Promise<PermissionReport> {
  const items: PermissionPreviewItem[] = [];
  const projects = new Map<string, { archived: boolean; principals: Set<string | null> }>();
  const accounts = new Map<string, boolean>();
  let first: Omit<PermissionPreviewResponse, "nextOffset" | "items"> | undefined;
  for (;;) {
    signal.throwIfAborted();
    const body: PermissionPreviewRequest = { limit, retainAgentWork };
    if (first) {
      body.version = first.version;
      body.offset = items.length;
    }
    const page = await request<PermissionPreviewResponse>("POST", "/api/permissions/preview", body, signal).catch((error: unknown) => {
      signal.throwIfAborted();
      if (error instanceof SyntaxError) throw new InconsistentPreviewError();
      throw error;
    });
    signal.throwIfAborted();
    check(page !== null && typeof page === "object" && Array.isArray(page.items));
    const { state, basis, agentWriteBoundary, agentWriteBoundaryRevision, version, total, nextOffset } = page;
    check(page.verified === false && page.catalogueCeilingsOnly === true && page.retainAgentWork === retainAgentWork);
    check(state === "unseeded" ? basis === "mapping" : (state === "seeded" || state === "active") && basis === "stored" && !retainAgentWork);
    check(Array.isArray(page.newActions) && page.newActions.every((a) => typeof a?.name === "string" && a.name.length > 0));
    const without = page.withoutFirstVersion;
    check(Array.isArray(without) && without.every((slug) => typeof slug === "string" && slug.length > 0) && (state !== "unseeded" || without.length === 0));
    const obstacles = page.fillingObstacles;
    check(Array.isArray(obstacles) && obstacles.every(isObstacle) && obstacles.some((o) => o.kind === "filled") === (state !== "unseeded"));
    check(["off", "log", "on"].includes(agentWriteBoundary) && Number.isSafeInteger(agentWriteBoundaryRevision) && agentWriteBoundaryRevision >= 0);
    check(typeof version === "string" && /^[a-f0-9]{64}$/.test(version) && Number.isSafeInteger(total) && total >= 0);
    if (!first) {
      first = { state, basis, retainAgentWork, agentWriteBoundary, agentWriteBoundaryRevision, version, total, verified: false, catalogueCeilingsOnly: true, newActions: page.newActions, withoutFirstVersion: without, fillingObstacles: obstacles };
    } else {
      check(first.version === version && first.total === total && first.state === state && first.basis === basis);
      check(first.agentWriteBoundary === agentWriteBoundary && first.agentWriteBoundaryRevision === agentWriteBoundaryRevision);
      check(first.withoutFirstVersion.join() === without.join() && JSON.stringify(first.fillingObstacles) === JSON.stringify(obstacles));
    }
    const end = items.length + page.items.length;
    check(page.items.length <= limit && (page.items.length > 0 || total === 0));
    check(end <= total && nextOffset === (end === total ? null : end));
    for (const value of page.items) {
      const item = checkedItem(value, retainAgentWork, state === "unseeded");
      const { project, archived, principalId, enabled } = item;
      const group = projects.get(project) ?? { archived, principals: new Set<string | null>() };
      check(group.archived === archived && !group.principals.has(principalId));
      // A project with no subjects has exactly one placeholder row.
      check(!group.principals.size || (principalId !== null && !group.principals.has(null)));
      if (principalId !== null && enabled !== null) {
        check(!accounts.has(principalId) || accounts.get(principalId) === enabled);
        accounts.set(principalId, enabled);
      }
      group.principals.add(principalId);
      projects.set(project, group);
      items.push(item);
    }
    onProgress?.(end, total);
    signal.throwIfAborted();
    if (nextOffset === null) return { ...first, items, ...summarizePermissions(items) };
  }
}
