import { describe, expect, it } from "vitest";
import en from "../../i18n/en/jobs";
import claudeinstall from "../../i18n/en/claudeinstall";
import computers from "../../i18n/en/computers";
import type { MachineToolsOut } from "../../api/toolsTypes";
import { CAUSE_KEYS, THING_KEYS, computerView, thisComputer } from "./computersModel";
import { checkOf, JOB_FILE_TEXTS, JOB_NAMES, JOB_REASONS, JOB_ROLES, JOB_STATES } from "./jobsModel";

describe("the background jobs page", () => {
  it("has an English text for every fixed word the API can send", () => {
    const keys = [...Object.values(JOB_NAMES), ...Object.values(JOB_ROLES), ...Object.values(JOB_STATES), ...Object.values(JOB_REASONS), ...Object.values(JOB_FILE_TEXTS)];
    expect(keys.filter((k) => !(k in en))).toEqual([]);
    expect(Object.keys(JOB_STATES).sort()).toEqual(["backoff", "finished", "needs attention", "old agent present", "running", "stopped", "unknown", "waiting"]);
    expect(Object.keys(JOB_REASONS)).toHaveLength(9);
  });
  it("shows a state as a check: running ok, waiting and restarting in progress, the ones that need a person as missing", () => {
    expect(checkOf("running")).toBe("ok");
    expect(checkOf("waiting")).toBe("checking");
    expect(checkOf("backoff")).toBe("checking");
    for (const s of ["stopped", "needs attention", "old agent present"] as const) expect(checkOf(s)).toBe("missing");
    expect(checkOf("unknown")).toBe("unknown");
  });
  it("never names a pid, a path or a log line in a text", () => {
    expect(Object.values(en).filter((v) => /\/Users|\/home|pid|chl_/.test(v))).toEqual([]);
  });
});

describe("the This computer page (CL-459, CL-768)", () => {
  const host = (over: Partial<MachineToolsOut>): MachineToolsOut => ({
    id: "h1", disabled: false, foldersOnly: false, receivedAt: "2026-10-16T10:00:00Z", observedAt: "2026-10-16T10:00:00Z", stale: false,
    doctorVersion: "x", os: "darwin", arch: "arm64", herdr: { installed: true, version: "1", sessions: [] }, docker: { installed: false, version: null },
    tailscale: { installed: false, version: null, serving: false }, twg: null, tools: [], keys: [], ...over,
  });
  const now = Date.parse("2026-10-16T10:05:00Z");
  it("has an English text for every cause, fix and thing it can name", () => {
    const keys = [...Object.values(CAUSE_KEYS).flatMap((c) => [c.what, c.fix]), ...Object.values(THING_KEYS)];
    expect(keys.filter((k) => !(k in computers))).toEqual([]);
  });
  it("never shows a row of Unknowns: the folder check alone and a computer that never reported are ONE notice, with a readable name", () => {
    const folders = computerView(host({ foldersOnly: true, herdr: { installed: null, version: null, sessions: [] }, docker: { installed: null, version: null }, tailscale: { installed: null, version: null, serving: false } }), now);
    expect(folders).toMatchObject({ notice: "folders_only", rows: [] });
    expect(computerView(host({ receivedAt: null }), now)).toMatchObject({ notice: "not_reported", rows: [] });
  });
  it("shows this install's own computer only, and counts the others recorded earlier for the one sentence (CL-768)", () => {
    const picked = thisComputer({ v: 2, machine: host({}), others: 2 });
    expect(picked.host?.id).toBe("h1");
    expect(picked.others).toBe(2);
    expect(thisComputer({ v: 2, machine: null, others: 1 })).toEqual({ host: null, others: 1 });
    expect(thisComputer(undefined)).toEqual({ host: null, others: 0 });
  });
  it("gives every row that could not be checked its own cause", () => {
    const tool = (name: string, over: object) => ({ tool: name, profile: "default", installed: true, version: "1", auth: "configured", authMethod: null, providers: [], capabilities: [], errorCode: null, ...over });
    const view = computerView(host({ tools: [tool("claude", { installed: null, auth: null, errorCode: "timeout" }), tool("codex", { auth: "unknown" }), tool("opencode", { installed: null, auth: null, errorCode: "exit_2" })] }), now);
    const cause = (key: string) => view.rows.find((r) => r.key === key)?.cause;
    expect([cause("claude:default"), cause("codex:default"), cause("opencode:default")]).toEqual(["timeout", "signin_unknown", "failed"]);
    expect(view.rows.filter((r) => r.state === "unknown").every((r) => r.cause !== null)).toBe(true);
  });
});

describe("the Claude Code install card (CL-248 Q2)", () => {
  it("has an English sentence for every answer word the server can send", () => {
    const words = ["ok", "already_present", "no_network", "bad_signature", "bad_release", "bad_checksum", "bad_codesign", "install_failed", "timeout", "unsupported", "not_ready", "cleanup_failed", "timeout_vendor_may_run", "unknown"];
    expect(words.filter((w) => !(`onboarding.claude.answer.${w}` in claudeinstall))).toEqual([]);
    expect(Object.keys(claudeinstall).filter((k) => k.startsWith("onboarding.claude.how."))).toHaveLength(6);
  });
  it("asks the question the owner approved, with the download site, the signature check, no password and no sign-in", () => {
    const text = claudeinstall["onboarding.claude.text"]!;
    for (const part of ["downloads.claude.ai", "signature", "asks for no password", "does not sign you in", "Install Claude Code now?"]) expect(text).toContain(part);
  });
});
