"""Read `command-status.json` of the desktop app's data folder (CL-332): which `crewhub`
command answers, from the sidecar's `install-command`. Read only here; the one write is the
owner's yes (`replace_dead_wrapper`), which runs the app's own program with one fixed argument
list. Like `desktop_jobs`: the file is not ours to trust (a regular file of this user, small,
no link), every value is checked, anything else is `unreadable`."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from crewhub_loops.contracts.desktop import FINGERPRINT_PATTERN, CommandOut
from crewhub_loops.domain.desktop_jobs import MAX_BYTES, _read
from crewhub_loops.fault_record import outside

STATES = ("ours", "dead_wrapper", "foreign")
TEXT = re.compile(r"^[^\x00-\x1f\x7f]{1,1000}$")
REPLACE_SECONDS = 20
ATTENTION = 4  # the program's "not replaced" exit
STALE = "The file is not the one that was shown. Nothing was changed."
NOT_REPLACED = "It was not replaced. Nothing was changed."


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and TEXT.match(value) else None


def _int(value: object, top: int) -> int | None:
    return (
        value
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= top
        else None
    )


def command_view(path: Path) -> CommandOut:
    if path == Path():
        return CommandOut(file="not_desktop")
    if not path.exists() and not path.is_symlink():
        return CommandOut(file="missing")
    raw = _read(path)
    if raw is None or len(raw) > MAX_BYTES:
        return CommandOut(file="unreadable")
    try:
        data: Any = json.loads(raw)
    except (ValueError, RecursionError, MemoryError):
        return CommandOut(file="unreadable")
    if not isinstance(data, dict) or data.get("state") not in STATES:
        return CommandOut(file="unreadable")
    fingerprint = data.get("fingerprint")
    if not (isinstance(fingerprint, str) and re.match(FINGERPRINT_PATTERN, fingerprint)):
        fingerprint = None
    return CommandOut(
        file="ok",
        state=data["state"],
        path=_text(data.get("path")),
        line=_text(data.get("line")),
        target=_text(data.get("target")) if data["state"] == "dead_wrapper" else None,
        fingerprint=fingerprint if data["state"] == "dead_wrapper" else None,
        size=_int(data.get("size"), 1_000_000) if data["state"] == "dead_wrapper" else None,
        modified=_int(data.get("modified"), 4_102_444_799)
        if data["state"] == "dead_wrapper"
        else None,
    )


class ReplaceFailedError(Exception):
    """The app's program did not answer as it should (did not start, too slow, or an exit code
    it never uses): nothing may be said about the file."""


def replace_dead_wrapper(tool: Path, status_file: Path, fingerprint: str) -> CommandOut:
    """The owner said yes. Runs `<data>/bin/crewhub-sidecar install-command --data-dir <data>
    --replace-dead-wrapper <fingerprint>`: the program re-reads the file, checks it is still
    exactly the one shown (the fingerprint) and still a dead wrapper, writes the new command to
    its own temporary name and renames it over (one atomic step; no backup, no restore). Only
    when the status says `dead_wrapper` with that fingerprint now (a stale card runs nothing).
    The answer is the status read again, with the program's one sentence when it did not
    replace; a program that did not answer is `ReplaceFailedError`, never a stale status."""
    before = command_view(status_file)
    if before.state != "dead_wrapper" or before.fingerprint != fingerprint:
        return before.model_copy(update={"message": STALE})
    data = status_file.parent.parent
    outside()
    try:
        done = subprocess.run(  # noqa: S603 - a fixed argument list, no shell, the app's program
            [
                str(tool),
                "install-command",
                "--data-dir",
                str(data),
                "--replace-dead-wrapper",
                fingerprint,
            ],
            check=False,
            capture_output=True,
            timeout=REPLACE_SECONDS,
            env={"HOME": str(Path.home())},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReplaceFailedError(type(exc).__name__) from None
    if done.returncode not in (0, ATTENTION):
        raise ReplaceFailedError(f"exit {done.returncode}")
    after = command_view(status_file)
    if done.returncode == 0:
        return after
    return after.model_copy(update={"message": _sentence(done.stderr)})


def _sentence(raw: bytes) -> str:
    """The last line the program wrote to stderr, cleaned, or a fixed one."""
    lines = [x for x in raw.decode("utf-8", "replace").splitlines() if x.strip()]
    text = lines[-1].strip() if lines else ""
    return text[:300] if TEXT.match(text[:300] or "x") and text else NOT_REPLACED
