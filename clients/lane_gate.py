#!/usr/bin/env python3
"""The gate-queue ownership of the lane watch (CL-107 K3b; PLAN-crewhub-loops-wake 3e, 3i, 5.2): is a quiet lane quiet because
its command waits in the gate (`ekinsol-gate-slot`) queue? Pure: text and numbers in, a verdict out; the caller runs the one
read-only command (`ekinsol-gate-slot --status`, NEVER another argument: any other one is run as a command under a slot) and
`herdr pane process-info --pane ID`.

`parse_status` takes the text of `--status` and keeps ONLY PIDS: the line is free text (paths, labels, commands written by other
lanes), so nothing else is read, kept or sent. A line that holds a slot (`slot-N.lock: busy …`) gives a holder pid; a line of the
queue (`#N …`, after the `queue …` heading) gives a waiter pid.

    slots: 2 (from …)
    slot-1.lock: busy — <label>: <command> pid 3919895 since 14:37:26
    queue (first in line on top):
      #259 <label>: <command> pid 3937646 since 14:37:49

A lane is gate-waiting only by PID: a queued or holding pid that is a DESCENDANT of the lane's pane shell pid (the process
ancestry through `/proc/<pid>/stat`). A label that looks like the lane's name proves nothing (it is free text any lane can
write) and is never matched; no shell pid for the pane means `none`.
"""

import re
from pathlib import Path
from typing import NamedTuple

MAX_BYTES = 64 * 1024
MAX_LINES = 400
MAX_PIDS = 200
MAX_DEPTH = 64  # ancestors followed from a pid
PID = re.compile(r"\bpid (\d{1,8}) since \d")  # the real field: `pid N since HH:MM:SS`; free text that says `pid 7` alone is not one
HOLDER = re.compile(r"^slot-\d+\.lock: busy\b")
HEADING = re.compile(r"^queue\b")
WAITER = re.compile(r"^\s*#\d+\b")


class Gate(NamedTuple):
    holders: tuple[int, ...]
    waiters: tuple[int, ...]

    @property
    def pids(self) -> tuple[int, ...]:
        return (*self.holders, *self.waiters)


def parse_status(text: str) -> Gate | None:
    """The pids of `ekinsol-gate-slot --status`, or None when the text is not that (nothing is guessed). Everything on a line
    but its pid is dropped."""
    if not isinstance(text, str) or len(text.encode("utf-8", "replace")) > MAX_BYTES:
        return None
    lines = text.splitlines()
    if len(lines) > MAX_LINES or not any(line.startswith("slots:") for line in lines):
        return None
    holders: list[int] = []
    waiters: list[int] = []
    in_queue = False
    for line in lines:
        if HEADING.match(line):
            in_queue = True
            continue
        found = PID.findall(line)
        if not found:
            continue
        pid = int(found[-1])  # the LAST one: the field comes after the free text
        if HOLDER.match(line) and not in_queue:
            holders.append(pid)
        elif in_queue and WAITER.match(line):
            waiters.append(pid)
    if len(holders) + len(waiters) > MAX_PIDS:
        return None
    return Gate(tuple(holders), tuple(waiters))


def parent_of(pid: int, proc: Path = Path("/proc")) -> int | None:
    """The parent of `pid` from `proc/<pid>/stat` (the field after the `(comm)`, which may hold spaces or parentheses)."""
    try:
        stat = (proc / str(pid) / "stat").read_text()
        return int(stat.rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return None


def descends_from(pid: int, ancestor: int, proc: Path = Path("/proc")) -> bool:
    """Is `pid` the process `ancestor` or one of its descendants (at most `MAX_DEPTH` steps up, never in a loop)?"""
    seen: set[int] = set()
    current: int | None = pid
    for _ in range(MAX_DEPTH):
        if current is None or current <= 1 or current in seen:
            return False
        if current == ancestor:
            return True
        seen.add(current)
        current = parent_of(current, proc)
    return False


def shell_pid_of(data: object) -> int | None:
    """The shell pid of a pane from `herdr pane process-info --pane ID`: exactly `result.process_info.shell_pid`, an integer. Nothing else
    of that reply is read (its foreground processes carry argv, cmdline and cwd, which never leave the reply). A missing key, a wrong
    type (a boolean, a string, a negative or huge number) is None: the lane's gate state is `none`, never waiting."""
    try:
        value = data["result"]["process_info"]["shell_pid"]  # type: ignore[index]
    except (KeyError, TypeError, IndexError):
        return None
    return value if type(value) is int and 1 < value < 2**31 else None


def match(gate: Gate | None, shell_pid: int | None, proc: Path = Path("/proc")) -> str:
    """`pid` when a holder or waiter of the gate descends from the pane's shell, else `none`. The label is never matched."""
    if gate is None or shell_pid is None:
        return "none"
    return "pid" if any(descends_from(pid, shell_pid, proc) for pid in gate.pids) else "none"
