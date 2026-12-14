"""CL-592.8: the closed vocabularies that belong to no single contract module, owned here once.

The words are NOT secrets and nothing here is a route: they only name what the server, the CLI
and the web say to each other. Every other closed list has its home (`common.py` for status, kind
and delivery reason, `lead_starts.py` for the 14 start answers a machine may send, `postman.py`,
`host_tasks.py`); the lists below had none, or two copies:

- `SetupAnswer`: the start words the CLI says on its own and the server never accepts
  (`LeadStartAnswer` stays the 14 words it validates). With them the CLI's `ANSWERS` is
  `LeadStartAnswer` plus these eight (22).
- `OwnerVerdict`: the words the CLI turns into an owner-facing sentence and an exit code
  (`OWNER_SENTENCES`).
- `CloneWord`: the outcome of a clone (`git.clone`, the project start): one definition for the
  host-task result (`host_tasks.py`) and the project start (`projects.py`).
- `ProgramKind`: the three programs a lane runs (`claude`, `codex`, `opencode`).
- `LanePlacement`: where a new agent's pane is made (`split`, `tab`, `space`).

Nothing is imported here: the contract modules import this one, never the other way round.
"""

from typing import Literal

SetupAnswer = Literal[
    "start_unconfirmed",
    "no_lead",
    "no_postman",
    "in_use",
    "lane_exists",
    "already_running",
    "restarted",
    "stale",
]

OwnerVerdict = Literal[
    "login_ended",
    "pairing_not_allowed",
    "operation_unsupported",
    "too_many_requests",
    "not_approved",
    "request_ended",
    "request_used",
    "request_stale",
    "not_your_team",
    "exists",
    "conflict",
    "authority_files",
    "too_many_attempts",
]

CloneWord = Literal[
    "cloned",
    "not_empty",
    "no_gh",
    "not_signed_in",
    "no_folder",
    "unsafe_folder",
    "exists_not_folder",
    "failed",
    "timeout",
    "too_big",
]

ProgramKind = Literal["claude", "codex", "opencode"]

LanePlacement = Literal["split", "tab", "space"]
