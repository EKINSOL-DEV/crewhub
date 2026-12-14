/* The background jobs page: which i18n text goes with each fixed word of GET /api/desktop/jobs, and which check state shows it.
   Plain literal keys, so the i18n test (every key has an English string) sees them. */
import type { JobReason, JobState } from "../../api/desktopTypes";
import type { CheckState } from "../primitives/Chip";

export const JOB_NAMES: Record<string, string> = {
  "host-watch": "jobs.name.host-watch", "postman-watch": "jobs.name.postman-watch", "team-probe": "jobs.name.team-probe",
};
export const JOB_ROLES: Record<string, string> = {
  "host-watch": "jobs.role.host-watch", "postman-watch": "jobs.role.postman-watch", "team-probe": "jobs.role.team-probe",
};
export const JOB_STATES: Record<JobState, string> = {
  waiting: "jobs.state.waiting", running: "jobs.state.running", backoff: "jobs.state.backoff", stopped: "jobs.state.stopped",
  "needs attention": "jobs.state.attention", finished: "jobs.state.finished", "old agent present": "jobs.state.oldAgent", unknown: "jobs.state.unknown",
};
export const JOB_REASONS: Record<JobReason, string> = {
  waiting_for_key_or_lead: "jobs.reason.waiting_for_key_or_lead", key_not_accepted: "jobs.reason.key_not_accepted",
  old_agent_unclear: "jobs.reason.old_agent_unclear", old_agent: "jobs.reason.old_agent", restarting: "jobs.reason.restarting",
  too_many_failures: "jobs.reason.too_many_failures", too_many_failures_herdr: "jobs.reason.too_many_failures_herdr",
  app_quitting: "jobs.reason.app_quitting", unknown: "jobs.reason.unknown",
};
export const JOB_FILE_TEXTS: Record<string, string> = {
  not_desktop: "jobs.file.not_desktop", missing: "jobs.file.missing", unreadable: "jobs.file.unreadable",
};

/** The check chip of a state: running is ok; waiting and restarting are in progress; stopped, needs attention and an old agent need a person. */
export function checkOf(state: JobState): CheckState {
  if (state === "running") return "ok";
  if (state === "waiting" || state === "backoff") return "checking";
  if (state === "stopped" || state === "needs attention" || state === "old agent present") return "missing";
  return "unknown";
}
