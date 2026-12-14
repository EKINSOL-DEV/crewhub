"""Read the desktop supervisor's `jobs-status.json` and turn it into fixed words (CL-297 S8). Read
only; never written, never echoed.

The file lives in the claimed data folder and is written by the supervisor (0600, replaced by a
rename). It is read here like any file that is not ours to
trust: opened without following a link or blocking, judged on its descriptor (a regular file of this
user, one link, small), read to a fixed maximum, and
every value checked against a closed list. Anything else is `unreadable`, never an error and never
part of the answer. A pid in the file is dropped.
"""

import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from crewhub_loops.contracts.desktop import JobOut, JobsResponse

MAX_BYTES = 65536
NAMES = ("host-watch", "postman-watch", "team-probe")
STATES = (
    "waiting",
    "running",
    "backoff",
    "stopped",
    "needs attention",
    "finished",
    "old agent present",
)
# The supervisor's exact sentences, by state. A sentence that is not here (or has a number in it) is
# mapped by its shape below; anything else has no reason.
EXACT = {
    ("waiting", "its key or the lead is not there yet"): "waiting_for_key_or_lead",
    ("needs attention", "its key is not accepted"): "key_not_accepted",
    (
        "needs attention",
        "could not tell safely whether an old launchd agent exists",
    ): "old_agent_unclear",
    ("old agent present", "remove the old launchd agent, then start again"): "old_agent",
    ("stopped", "app is quitting"): "app_quitting",
}
BACKOFF = re.compile(r"^(failed to start|ended by itself|failed): restart in [0-9.]+ s$")
FAILURES = re.compile(
    r"^[0-9]{1,3} failures in [0-9]{1,3} minutes: see the log( \(is herdr running\?\))?$"
)


def _reason(state: str, word: object) -> str | None:
    if state == "running":
        return None  # a running job has nothing to explain
    if not isinstance(word, str) or len(word) > 200:
        return "unknown"
    if (state, word) in EXACT:
        return EXACT[(state, word)]
    if state == "backoff" and BACKOFF.match(word):
        return "restarting"
    if state == "stopped" and FAILURES.match(word):
        return (
            "too_many_failures_herdr"
            if word.endswith("(is herdr running?)")
            else "too_many_failures"
        )
    # Every other non-running state or sentence: a line of text still shows ("unknown"), never
    # nothing. What the supervisor writes: `waiting` with "its key or the lead is not there yet"
    # (a code above); `finished` is never written by it today (an exit 0 goes through the restart
    # accounting as `backoff`), so `finished` has no sentence and gets "unknown" on purpose; the
    # state `unknown` is this module's own word for a state it does not know.
    return "unknown"


def _count(value: object) -> int:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10**6
        else 0
    )


def _since(value: object) -> int | None:
    """The start time as the validated epoch integer, or None; the page turns it into an age."""
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value < 4_102_444_800:
        return None
    return value


def _read(path: Path) -> bytes | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            return None
        if info.st_size > MAX_BYTES:
            return None
        return os.read(fd, MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)


def jobs_view(path: Path) -> JobsResponse:
    if path == Path():
        return JobsResponse(file="not_desktop", jobs=[])
    try:
        os.lstat(path)
    except FileNotFoundError:
        return JobsResponse(file="missing", jobs=[])
    except OSError:
        return JobsResponse(file="unreadable", jobs=[])
    raw = _read(path)
    if raw is None or len(raw) > MAX_BYTES:
        return JobsResponse(file="unreadable", jobs=[])
    try:
        data: Any = json.loads(raw)
    except (
        ValueError,
        RecursionError,
        MemoryError,
    ):  # deeply nested or odd JSON: the fixed word, never a 500
        return JobsResponse(file="unreadable", jobs=[])
    if not isinstance(data, dict):
        return JobsResponse(file="unreadable", jobs=[])
    jobs: list[JobOut] = []
    for name in NAMES:  # the three known names, in this order; any other key in the file is ignored
        entry = data.get(name)
        if not isinstance(entry, dict):
            continue
        state = entry.get("state")
        state = state if state in STATES else "unknown"
        code = entry.get("last_exit")
        jobs.append(
            JobOut.model_validate(
                dict(
                    name=name,
                    state=state,
                    reason=_reason(state, entry.get("word")),
                    since=_since(entry.get("since")),
                    restarts=_count(entry.get("restarts")),
                    last_exit=code
                    if isinstance(code, int) and not isinstance(code, bool) and -1 <= code <= 255
                    else None,
                )
            )
        )
    return JobsResponse(file="ok" if jobs else "unreadable", jobs=jobs)
