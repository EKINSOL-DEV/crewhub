// The read model of GET /api/desktop/jobs (CL-297 S8, services/api/src/crewhub_loops/contracts/desktop.py), JSON camelCase.
// Fixed words only: a state and a reason CODE, never a sentence, a pid, a path or a log line.

// JobOut and JobsResponse are generated from the contract (CL-610.2).
export type { JobOut, JobsResponse } from "./types";

export type JobName = "host-watch" | "postman-watch" | "team-probe";
export type JobState = "waiting" | "running" | "backoff" | "stopped" | "needs attention" | "finished" | "old agent present" | "unknown";
export type JobReason =
  | "waiting_for_key_or_lead" | "key_not_accepted" | "old_agent_unclear" | "old_agent"
  | "restarting" | "too_many_failures" | "too_many_failures_herdr" | "app_quitting" | "unknown";

/** GET /api/desktop/command (CL-332): which `crewhub` command answers at ~/.local/bin/crewhub. `ours` = the app's own; `dead_wrapper` = a leftover whose program is gone (the owner may have it replaced);
    `foreign` = another command, left alone. `path`/`line` are of this machine (an admin reads them); `line` is the one line that runs the app's doctor. */
export interface CommandResponse {
  v: 1;
  file: "ok" | "not_desktop" | "missing" | "unreadable";
  state: "ours" | "dead_wrapper" | "foreign" | null;
  path: string | null;
  line: string | null;
  target: string | null;
  /** sha256:device:inode:size of the exact file the card shows; the owner's yes carries it. */
  fingerprint: string | null;
  size: number | null;
  /** Epoch seconds of the file's last change. */
  modified: number | null;
  /** Only on the answer to a replace that did not happen: why. */
  message: string | null;
}

/** GET/PUT /api/desktop/sharing (CL-347): the Tailscale name the owner allowed for the desktop app. `active` = in force now (an account exists and setup is closed). */
export interface SharingResponse {
  host: string | null;
  active: boolean;
  /** The sharing port `tailscale serve` points at (the app's port + 1, on 127.0.0.1); null when it would be out of range. */
  port: number | null;
  /** Whether that port is open now: only while sharing is in force. */
  listening: boolean;
}
