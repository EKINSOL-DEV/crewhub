/* Settings → Tools, the model: what a report says becomes one row per tool with one of the four check states, and an age. Pure, so
   the states are tested without a page. `installed: null` is the lookup that failed: it is "unknown", never "missing". */
import type { CheckState } from "../primitives/Chip";
import type { MachineToolsOut, ToolOut } from "../../api/toolsTypes";

export type RowState = Exclude<CheckState, "checking">;

export const STALE_AFTER_MS = 60 * 60 * 1000;

/** The state of one tool. Software without a sign-in (herdr, Docker, Tailscale) passes `auth: undefined`. */
export function rowState(installed: boolean | null, auth?: string | null): RowState {
  if (installed === null) return "unknown";
  if (installed === false) return "missing";
  if (auth === undefined) return "ok";
  if (auth === "configured") return "ok";
  if (auth === "not_authenticated") return "signin";
  return "unknown"; // `unknown`, a missing auth, anything else: the report does not say
}

export interface ToolRow {
  key: string;
  /** i18n key of the display name, or the raw tool name for a tool this page does not know. */
  name: string;
  known: boolean;
  profile: string | null;
  state: RowState;
  /** The tool for the fix texts (`tools.fix.<tool>.<state>`), when there is one. */
  fix: string | null;
  version: string | null;
  /** How the sign-in was made (`claude.ai`), for tools that report it. */
  authMethod: string | null;
  detail: { kind: "sessions"; total: number; running: number } | { kind: "providers"; names: string[] } | { kind: "serving" } | null;
  reason: string | null;
  vendor: string | null;
}

const KNOWN: Record<string, { name: string; vendor: string | null }> = {
  claude: { name: "tools.claude", vendor: "https://docs.claude.com/en/docs/claude-code/overview" },
  codex: { name: "tools.codex", vendor: "https://github.com/openai/codex" },
  opencode: { name: "tools.opencode", vendor: "https://opencode.ai" },
};
const FIXABLE = new Set(["herdr", "claude", "codex", "opencode", "docker", "tailscale"]);

/** Why a check is unknown: the doctor's error code (`timeout`, `unparsable`, `too_large`, `unresolved`, `exit_N`), else none given. */
const reasonOf = (code: string | null): string => code ?? "none";

function toolRow(t: ToolOut): ToolRow {
  const known = KNOWN[t.tool];
  const state = rowState(t.installed, t.auth ?? null);
  return {
    key: `${t.tool}:${t.profile}`,
    name: known?.name ?? t.tool,
    known: known !== undefined,
    profile: t.profile === "default" ? null : t.profile,
    state,
    fix: FIXABLE.has(t.tool) ? t.tool : null,
    version: t.version,
    authMethod: t.authMethod,
    detail: t.providers.length ? { kind: "providers", names: t.providers } : null,
    reason: state === "unknown" ? reasonOf(t.errorCode) : null,
    vendor: known?.vendor ?? null,
  };
}

/** The rows of a host, in a fixed order: herdr, the agent tools (as reported), Docker, Tailscale. */
export function hostRows(host: MachineToolsOut): ToolRow[] {
  const rows: ToolRow[] = [];
  if (host.herdr) {
    const sessions = host.herdr.sessions;
    rows.push({
      key: "herdr", name: "tools.herdr", known: true, profile: null, state: rowState(host.herdr.installed), fix: "herdr",
      version: host.herdr.version, authMethod: null, detail: sessions.length ? { kind: "sessions", total: sessions.length, running: sessions.filter((s) => s.running).length } : null,
      reason: host.herdr.installed === null ? "none" : null, vendor: null,
    });
  }
  rows.push(...host.tools.map(toolRow));
  if (host.docker) {
    rows.push({
      key: "docker", name: "tools.docker", known: true, profile: null, state: rowState(host.docker.installed), fix: "docker",
      version: host.docker.version, authMethod: null, detail: null, reason: host.docker.installed === null ? "none" : null, vendor: "https://docs.docker.com/get-docker/",
    });
  }
  if (host.tailscale) {
    rows.push({
      key: "tailscale", name: "tools.tailscale", known: true, profile: null, state: rowState(host.tailscale.installed), fix: "tailscale",
      version: host.tailscale.version, authMethod: null, detail: host.tailscale.serving ? { kind: "serving" } : null,
      reason: host.tailscale.installed === null ? "none" : null, vendor: "https://tailscale.com/download",
    });
  }
  return rows;
}

/** Stale: the server said so, or the last report is older than an hour by the clock of this page (the page polls every 30 s, so the
    flag may lag by that much). A host that never reported is stale. */
export function isStale(host: MachineToolsOut, now: number): boolean {
  if (host.stale || !host.receivedAt) return true;
  return now - Date.parse(host.receivedAt) > STALE_AFTER_MS;
}
