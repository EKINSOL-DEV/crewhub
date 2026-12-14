/* Settings → This computer, the model (CL-459, points 5 to 7; CL-768: crewhub works with ONE computer): what this computer's report
   says, in plain words. Pure, so the cases are tested without a page. The old page showed three different causes as one word, "Unknown"; here every row that could not be
   checked says WHY and names the ONE thing to do. A report that never came, and a report that only holds the folder check
   (the `deploy-folders` host), are ONE notice for the whole computer, not a row of Unknowns. */
import type { MachineToolsOut, ToolsResponse } from "../../api/toolsTypes";
import { hostRows, isStale, type RowState } from "./toolsModel";


export type Cause =
  | "not_reported" | "folders_only" | "stale"
  | "timeout" | "unparsable" | "too_large" | "unresolved" | "failed" | "signin_unknown" | "no_answer";

/** Every cause has a sentence and one action, as keys (the unit test checks each has an English text). */
export const CAUSE_KEYS: Record<Cause, { what: string; fix: string }> = {
  not_reported: { what: "computers.cause.not_reported", fix: "computers.fix.report" },
  folders_only: { what: "computers.cause.folders_only", fix: "computers.fix.report" },
  stale: { what: "computers.cause.stale", fix: "computers.fix.report" },
  timeout: { what: "computers.cause.timeout", fix: "computers.fix.report" },
  unparsable: { what: "computers.cause.unparsable", fix: "computers.fix.report" },
  too_large: { what: "computers.cause.too_large", fix: "computers.fix.report" },
  unresolved: { what: "computers.cause.unresolved", fix: "computers.fix.folder" },
  failed: { what: "computers.cause.failed", fix: "computers.fix.report" },
  signin_unknown: { what: "computers.cause.signin_unknown", fix: "computers.fix.signin" },
  no_answer: { what: "computers.cause.no_answer", fix: "computers.fix.report" },
};

/** The plain name of each thing a computer can have (CL-456: agent software, agent terminals, Tailscale network). */
export const THING_KEYS: Record<string, string> = {
  claude: "computers.thing.claude", codex: "computers.thing.codex", opencode: "computers.thing.opencode",
  herdr: "computers.thing.herdr", docker: "computers.thing.docker", tailscale: "computers.thing.tailscale",
};

export interface PlainRow {
  key: string;
  /** i18n key when the thing is known, else the raw name. */
  name: string;
  known: boolean;
  state: RowState;
  /** "Installed" for software without a sign-in, else the state's own word. */
  softwareOnly: boolean;
  version: string | null;
  cause: Cause | null;
  /** The tool for the install/sign-in fix texts (`tools.fix.<tool>.<state>`). */
  fix: string | null;
}

export interface ComputerView {
  id: string;
  /** Set when the whole computer cannot be read: ONE notice instead of rows. */
  notice: Cause | null;
  rows: PlainRow[];
}

export const isFoldersOnly = (host: MachineToolsOut): boolean =>
  host.foldersOnly || // the server's word for the container road's folder reporter (CL-768: no label is sent)
  (host.receivedAt !== null && host.tools.length === 0 && host.herdr?.installed === null && host.docker?.installed === null && host.tailscale?.installed === null);

function causeOf(host: MachineToolsOut, key: string, reason: string | null): Cause {
  const tool = host.tools.find((t) => `${t.tool}:${t.profile}` === key);
  if (tool && tool.installed === true && tool.errorCode === null) return "signin_unknown";
  if (reason === "timeout" || reason === "unparsable" || reason === "too_large" || reason === "unresolved") return reason;
  if (reason !== null && /^exit_\d+$/.test(reason)) return "failed";
  return "no_answer";
}

export function computerView(host: MachineToolsOut, now: number): ComputerView {
  const base = { id: host.id };
  if (host.receivedAt === null) return { ...base, notice: "not_reported", rows: [] };
  if (isFoldersOnly(host)) return { ...base, notice: "folders_only", rows: [] };
  const rows: PlainRow[] = hostRows(host).map((r) => ({
    key: r.key, name: r.known ? (THING_KEYS[r.fix ?? ""] ?? r.name) : r.name, known: r.known, state: r.state,
    softwareOnly: r.fix === "herdr" || r.fix === "docker" || r.fix === "tailscale",
    version: r.version, cause: r.state === "unknown" ? causeOf(host, r.key, r.reason) : null, fix: r.fix,
  }));
  return { ...base, notice: isStale(host, now) ? "stale" : null, rows };
}

/** CL-768: crewhub works with ONE computer, the local host its install registered (Tools v2's `machine`, null before it is enrolled).
    Every screen reads this computer through here. `others` counts the hosts recorded besides it (the server sends only the count), for
    the one sentence that says they are no longer shown. */
export function thisComputer(tools: ToolsResponse | null | undefined): { host: MachineToolsOut | null; others: number } {
  return { host: tools?.machine ?? null, others: tools?.others ?? 0 };
}

/** This computer can start a lead: not disabled, not the folders-only key, with an access key that is not revoked. */
export const canStartLeads = (host: MachineToolsOut): boolean =>
  !host.disabled && !host.foldersOnly && host.keys.some((k) => k.revokedAt === null);
