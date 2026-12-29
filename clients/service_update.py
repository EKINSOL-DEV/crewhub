"""`crewhub service update <crewhub-loops-TAG.tar.gz>`, its RECOVERY, and `crewhub service restore <file>` (CL-536 slice 5; plan section 3). Standard library only.

THE ORDER (the coordinator's: stop, backup, migrate, flip ONE pointer, start; every name below is a STEP in `UPDATE_STEPS`, and the code calls `step(name)` at each boundary):
(1) refuse early; VERIFY the signed release (`service_extract`: SHA256SUMS signed by the key pinned at install, the tarball's digest, slice 2's member check) and EXTRACT it
into a fresh folder beside the old release (the old one keeps serving; nothing of the data is touched), name the plugins of the old release that it does not have (CL-937), and ask it which plugin it would not run (CL-915); (2) STOP: the journal and `XS/update/IN-PROGRESS` are written (the
launcher refuses every ordinary start from here), the units are stopped, BOTH ports must refuse connections, the owner lock is TAKEN; (3) BACKUP: a verified archive and a
one-run proof, made DURABLE (files and folder) before the migration is journaled (no verified archive: nothing changed, the old release starts again); (4) MIGRATE through the
launcher's CANDIDATE mode (the one-shot token, the inherited lock; it never listens), then `integrity_check` and the schema must be the new release's; (5) COMMIT: the ONE pointer
`XD/current` is flipped by an atomic rename and its parent folder fsynced; (6) the manifest, IN-PROGRESS removed, the lock let go, the units started, the journal says `done`.
EVERY change is made durable with the helpers of `service_fs` (the file AND its parent folder). The journal (`XS/update/journal`, one JSON line per phase) records the phases.

RECOVERY (`crewhub service update` with no argument, after a crash, a reboot or a kill; the launcher's refusal names it; `crewhub service start` runs the same check first).
It does NOT trust the journal's last phase: it READS THE POINTER as the disk has it, stops our units (must succeed) and takes the owner lock, then:
- the pointer names the OLD release: the new one never started, so no write can exist on the new schema. If the update had reached the migration, the verified snapshot is
  restored (what is replaced is MOVED aside, never deleted) and the old release starts; before the migration the data was never touched;
- the pointer names the NEW release: writes MAY exist, so there is no restore, ever. The pointer is made durable FIRST (an fsync of its folder, before anything starts), then the
  update is finished forward;
- the pointer names neither, the journal cannot be read, or the snapshot cannot be verified: it refuses and starts nothing; IN-PROGRESS stays and the message says what to look at.
Every step of the recovery is resumable (see `service_restore` for its intermediate files). THE LAST WINDOW: IN-PROGRESS removed but the units not yet started: the journal has no
terminal line (`done` / `rolled-back`), so the next `crewhub service update` (or `crewhub service start`) sees the unfinished journal and starts the units.
After the flip there is no automatic rollback (users may have written): `service restore <the update's snapshot>` is the person's choice, and it then also switches the pointer
back to the previous release (durably) once the backup is on the disk and before a live file moves, and starts THAT release.

ONE AT A TIME (CL-927): an update (a tarball, `--latest`, or no argument) and a restore hold the `XD/releases` folder locked from before their first look at the install until their
last line; a second one refuses at once. The order with the owner lock is always: this one first.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import hashlib
import json
import os
import plistlib
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path

import service_backup
import service_extract
import service_fs
import service_restore

UPDATE_STEPS = (
    "staged", "in-progress-written", "units-stopped", "ports-closed", "lock-taken", "backup-made", "backup-durable", "migrating-journaled", "token-written",
    "candidate-done", "migrated-checked", "migrated-journaled", "before-flip", "renamed-before-fsync", "fsynced", "committed-journaled", "units-placed-journaled", "support-installed", "manifest-updated",
    "in-progress-removed", "units-started",
)  # fmt: skip
RECOVERY_STEPS = (
    "recover-stopped", "recover-locked", "recover-pointer-synced", "recover-old-manifest", "recover-old-in-progress-removed", "recover-old-units-started",
    *service_restore.RESTORE_STEPS,
)  # fmt: skip
ROLLBACK_STEPS = ("rollback-named", "rollback-before-flip", "rollback-renamed-before-fsync", "rollback-fsynced", "rollback-settled")  # around service_restore's own steps
ALL_STEPS = frozenset(UPDATE_STEPS) | frozenset(RECOVERY_STEPS) | frozenset(ROLLBACK_STEPS)
PHASES = ("begin", "stopped", "locked", "backed-up", "migrating", "migrated", "committed", "done")
TERMINAL = ("done", "rolled-back", "aborted")
RESTORE_WORD = "restore"


def step(deps, name: str) -> None:  # noqa: ANN001
    assert name in ALL_STEPS, name  # a boundary that is not in the list would escape the power-cut test
    deps.checkpoint(name)


# ------------------------------------------------------------------------------------------------------------------------------ small things
def _man(deps, lay) -> dict:  # noqa: ANN001
    try:
        data = json.loads(deps.fs.read_bytes(lay.xc / "service.json"))
    except (OSError, ValueError, service_fs.UnsafePath):
        return {}
    return data if isinstance(data, dict) else {}


def _man_write(deps, lay, manifest: dict) -> None:  # noqa: ANN001
    service_fs.d_replace(deps.fs, lay.xc / "service.json", json.dumps(manifest).encode(), 0o600)


def _our_units(cmd, deps, lay) -> list[str]:  # noqa: ANN001
    out = []
    for name in lay.names.units:
        try:
            if lay.names.darwin:
                info = deps.fs.lstat(lay.units / name)
                if info is None or info.kind != "file":
                    continue
            if lay.names.ours(deps.fs.read_bytes(lay.units / name, 4096).decode("utf-8", "replace")):
                out.append(name)
        except (OSError, service_fs.UnsafePath):
            continue
    return out


def _mac_installed_names(cmd, deps, lay):  # noqa: ANN001, ANN202
    """The manifest selects the labels. Require the marked launcher and CLI to agree
    before even a read-only launchctl call, including on recovery and reload."""
    def read(path: Path, forbidden: int) -> bytes:
        info = deps.fs.lstat(path)
        if (info is None or info.kind != "file" or info.uid != os.getuid() or info.nlink != 1
                or info.mode & forbidden or not 0 < info.size <= 65536):
            raise cmd.Refused("cannot verify this install's macOS service files")
        data = deps.fs.read_bytes(path, 65536)
        if len(data) != info.size or deps.fs.lstat(path) != info:
            raise cmd.Refused("the service configuration changed during the update")
        return data

    try:
        manifest = json.loads(read(lay.xc / "service.json", 0o077))
        if (not isinstance(manifest, dict) or manifest.get("v") != 1
                or not isinstance(manifest.get("install_id"), str)
                or not re.fullmatch(r"[a-f0-9]{16,64}", manifest["install_id"])
                or not isinstance(manifest.get("port"), int) or not isinstance(manifest.get("release"), str)):
            raise cmd.Refused("cannot verify this install's service manifest")
        suffix = manifest.get("label_suffix", "")
        if "label_suffix" in manifest and (not isinstance(suffix, str) or not cmd.LAB_SUFFIX.fullmatch(suffix) or "--" in suffix):
            raise cmd.Refused("invalid service label suffix in the manifest")
        names = cmd.Names(True, suffix)
        if names != lay.names or names != cmd.names(deps):
            raise cmd.Refused("CREWHUB_LAB_SUFFIX does not match the installed service")
        raw = read(lay.units / names.server, 0o022)
        if not names.ours(raw.decode("utf-8")):
            raise cmd.Refused("the service agent file is not this install's")
        agent = plistlib.loads(raw)
    except cmd.Refused:
        raise
    except Exception:  # noqa: BLE001 - malformed service files must refuse without displaying their contents
        raise cmd.Refused("cannot verify the service manifest and installed agent") from None
    env = agent.get("EnvironmentVariables") if isinstance(agent, dict) else None
    if (not isinstance(env, dict) or agent.get("Label") != names.label(names.server)
            or agent.get("ProgramArguments") != [str(lay.xd / "bin/crewhub-launch")]
            or env.get("HOME") != str(lay.home) or env.get("CREWHUB_LAB_SUFFIX") != suffix):
        raise cmd.Refused("the installed service agent does not match the manifest")
    return names


def _mac_check_agents(cmd, deps, lay, *, deadline: float, started: list[str] | None = None) -> list[str]:  # noqa: ANN001
    """Probe each expected label even when a plist cannot be read. An older install may
    lack a watcher only if both its job and its file are absent."""
    names = _mac_installed_names(cmd, deps, lay)
    ours = _our_units(cmd, deps, lay)
    units = []
    try:
        for unit in (*names.jobs, names.server):
            probe = min(deadline, deps.monotonic() + cmd.MAC_UPDATE_PROBE_S)
            loaded = cmd._mac_loaded(deps, lay, unit, deadline=probe)  # noqa: SLF001
            if unit not in ours:
                if loaded or unit == lay.names.server or deps.fs.lstat(lay.units / unit) is not None:
                    raise cmd.Refused(f"cannot confirm this install's agent file for {lay.names.label(unit)}")
            else:
                units.append(unit)
            if started is not None and (loaded != (unit in started) or loaded != (unit in ours)):
                raise cmd.Refused(f"launchd could not confirm the requested start of {lay.names.label(unit)}")
        if deps.monotonic() >= deadline:
            raise cmd.Refused("launchd did not confirm the service agents before the deadline")
    except (OSError, ValueError, service_fs.UnsafePath, subprocess.SubprocessError):
        raise cmd.Refused("launchd could not confirm this install's agents") from None
    return units


def _units_stop(cmd, deps, lay, *, deadline: float | None = None) -> bool:  # noqa: ANN001
    if not lay.names.darwin:
        ours = _our_units(cmd, deps, lay)
        units = [u for u in (*lay.names.jobs, lay.names.server) if u in ours]
        return lay.names.server not in ours or cmd.systemctl(deps, "stop", *units).returncode == 0

    # bootout returns while a watcher may still be closing. A kickstart of that
    # departing job can succeed and then disappear, even with a healthy API.
    # Use the same ownership checks and shared shutdown deadline as service stop.
    try:
        if deadline is None:  # recovery has no staging preflight
            deadline = deps.monotonic() + STOP_WAIT_S
        units = _mac_check_agents(cmd, deps, lay, deadline=deadline)
        own = _capture_own(deps, lay, deadline=deadline)
        departing = cmd._mac_owner(lay)  # noqa: SLF001
        if cmd.systemctl(deps, "stop", *units, strict=True, deadline=deadline).returncode != 0:
            raise cmd.Refused("launchd could not stop this install's agents")
        expected = [*lay.names.jobs, lay.names.server]
        cmd._mac_wait_stopped(deps, lay, expected, own, departing, deadline=deadline)  # noqa: SLF001
    except (cmd.Refused, OSError, ValueError, subprocess.SubprocessError) as exc:
        why = str(exc) if isinstance(exc, cmd.Refused) else "could not confirm shutdown with launchd"
        raise cmd.Refused(f"{why}. The update is paused. Check `crewhub service status`, then retry `crewhub service update` without arguments.") from None
    return True


def _units_start(cmd, deps, lay, placed: list[str] | tuple[str, ...] = ()) -> bool:  # noqa: ANN001
    """Start our units; True only when systemd says every one started. A failed start is never reported as a started service. Before ANY unit is started systemd is told to re-read its
    unit files, unconditionally (a cut update may have replaced a unit file and never told it) and the reload must succeed: a failed reload is red and nothing is started.
    CL-776: `placed` are the units THIS update placed (`units-placed` in its journal): on Linux each one that is ours and enabled by an install is ENABLED after the reload and before
    the start (`systemctl enable` of an enabled unit changes nothing, so a run after a cut does it again safely); a refused enable is red and nothing is started. On macOS the start
    itself loads a placed agent, and launchd loads it at the next login from its folder."""
    if lay.names.darwin:
        deadline = deps.monotonic() + STOP_WAIT_S
        try:
            ours = _mac_check_agents(cmd, deps, lay, deadline=deadline)
            units = [lay.names.server, *(j for j in lay.names.jobs if j in ours)]
            if cmd.systemctl(deps, "start", *units, strict=True, deadline=deadline).returncode != 0:
                return False
            _mac_check_agents(cmd, deps, lay, deadline=deadline, started=units)
        except (cmd.Refused, OSError, ValueError, subprocess.SubprocessError) as exc:
            deps.out(f"RED: {exc}" if isinstance(exc, cmd.Refused) else "RED: launchd could not confirm this install's agents")
            return False
        return True
    ours = _our_units(cmd, deps, lay)
    if lay.names.server not in ours:
        return False
    if cmd.systemctl(deps, "daemon-reload").returncode != 0:
        deps.out("RED: systemd could not re-read its unit files, so nothing was started; `crewhub service update` (no argument) or `crewhub service start` tries again")
        return False
    enable = [u for u in lay.names.enable if u in placed and u in ours]
    if enable and cmd.systemctl(deps, "enable", *enable).returncode != 0:
        deps.out(f"RED: systemd could not enable {', '.join(enable)}, which this update added, so nothing was started; `crewhub service update` (no argument) tries again")
        return False
    return cmd.systemctl(deps, "start", lay.names.server, *[j for j in lay.names.jobs if j in ours]).returncode == 0


STOP_WAIT_S = 30
DOWN = "the old release did not come back: crewhub is stopped. Start it, then look at it, with these:\n    crewhub service start\n    crewhub service status"


def _answers(cmd, deps, lay, rid: str) -> bool:  # noqa: ANN001
    """Wait for health to name this install and release within the same startup budget as `service start`.
    Each slow query uses up its share of the monotonic deadline."""
    manifest = _man(deps, lay)
    deadline = deps.monotonic() + cmd.startup_wait_s(deps)
    while True:
        ok, install, release = cmd.health_view(deps.health(manifest["port"]))
        if ok and install == manifest["install_id"] and release == rid:
            return True
        if deps.monotonic() >= deadline:
            return False
        deps.sleep(1)


def _capture_own(deps, lay, *, deadline: float | None = None) -> tuple[int, str | None] | None:  # noqa: ANN001
    """BEFORE the stop: the service's own main process and who it is (start time and command), or None when it has none (it is not running). Read first, because once launchd has unloaded the
    job nothing names the process any more while it may still be closing and holding its port."""
    options = {"deadline": deadline} if deadline is not None else {}
    pid = deps.unit_pid(lay.names.server, **options)
    if pid <= 0:
        return None
    return pid, deps.pid_identity(pid, **options)  # an identity that cannot be read is None here: UNKNOWN, never "no process"


def _own_gone(deps, lay, own: tuple[int, str | None] | None, *, deadline: float | None = None) -> bool:  # noqa: ANN001
    """The service's OWN job is no longer running (launchd: not running or not loaded; systemd: inactive) AND THAT process is gone: the OS says the pid does not exist, or an identity that was
    READ now differs from the one read before the stop (the pid was reused). An identity that cannot be read is UNKNOWN, not gone: the wait goes on."""
    options = {"deadline": deadline} if deadline is not None else {}
    if deps.unit_state(lay.names.server, **options) in ("active", "activating", "reloading", "deactivating"):
        return False
    return _process_gone(deps, own, deadline=deadline)


def _process_gone(deps, own: tuple[int, str | None] | None, *, deadline: float | None = None) -> bool:  # noqa: ANN001
    """After the job check, prove that the captured launcher exited or its PID was reused."""
    if own is None:
        return True
    pid, who = own
    if not deps.pid_alive(pid):
        return True
    options = {"deadline": deadline} if deadline is not None else {}
    now = deps.pid_identity(pid, **options)
    return who is not None and now is not None and now != who


def _wait_own_gone(deps, lay, own: tuple[int, str | None] | None) -> bool:  # noqa: ANN001
    """After the stop: wait until a real deadline of STOP_WAIT_S seconds (a monotonic clock) for the service's own job and process to be gone, BEFORE the port is judged: a closing service still
    holds its port for a moment. False: it did not stop in time."""
    deadline = deps.monotonic() + STOP_WAIT_S
    while True:
        try:
            if _own_gone(deps, lay, own, deadline=deadline):
                return True
        except subprocess.TimeoutExpired:
            return False
        remaining = deadline - deps.monotonic()
        if remaining <= 0:
            return False
        deps.sleep(min(1, remaining))


def _absolute(deps, given: str) -> Path:  # noqa: ANN001
    """A path given on the command line, made absolute from the working directory BEFORE any descriptor walk (the walk starts at `/` and refuses a relative path)."""
    path = Path(given)
    return path if path.is_absolute() else deps.cwd() / path


def _drop_token(deps, lay) -> None:  # noqa: ANN001
    """The one-shot candidate token: the launcher consumes it, but a cut between its writing and the candidate run leaves it, and a left token would block the next update."""
    token = _update_dir(lay) / "candidate-token"
    if deps.fs.exists(token):
        service_fs.d_unlink(deps.fs, token)


def _tag_key(tag: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", tag))


def _pointer_tag(deps, lay) -> str | None:  # noqa: ANN001
    target = deps.fs.readlink(lay.xd / "current")
    return target[len("releases/") :] if target and target.startswith("releases/") else None


def _update_dir(lay) -> Path:  # noqa: ANN001
    return lay.xs / "update"


def journal_add(deps, lay, jid: str, phase: str, **extra: object) -> None:  # noqa: ANN001
    line = json.dumps({"id": jid, "phase": phase, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(deps.now())), **extra}) + "\n"
    service_fs.d_append(deps.fs, _update_dir(lay) / "journal", line.encode())


def journal_all(deps, lay) -> list[dict]:  # noqa: ANN001
    try:
        raw = deps.fs.read_bytes(_update_dir(lay) / "journal").decode("utf-8", "replace")
    except (OSError, service_fs.UnsafePath):
        return []
    out = []
    for line in raw.splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            out.append(entry)
    return out


def _in_progress(deps, lay) -> str | None:  # noqa: ANN001
    try:
        return deps.fs.read_bytes(_update_dir(lay) / "IN-PROGRESS", 256).decode().strip() or None
    except (OSError, service_fs.UnsafePath):
        return None


def _only_marked(deps, lay) -> str | None:  # noqa: ANN001
    """The id of the last update when the disk PROVES that it got no further than an EMPTY `IN-PROGRESS`: up to v2026.12.16.1 that file was made before it was written, so a cut or a
    full disk there left it empty. Every later phase is journaled only after the mark is whole. None: not proven (another mark, a later phase, a line that cannot be read, a pointer,
    a manifest or a database that is not the old release's)."""
    fs = deps.fs
    try:
        if fs.read_bytes(_update_dir(lay) / "IN-PROGRESS", 256) != b"":
            return None
        entries = [json.loads(line) for line in fs.read_bytes(_update_dir(lay) / "journal").decode().rpartition('"phase": "begin"')[2].splitlines()[1:]]
        begin = next(e for e in reversed(journal_all(deps, lay)) if e.get("phase") == "begin")
        old, dbfile = begin["old"], lay.xs / "state" / "crewhub.db"
        if any(e["id"] != begin["id"] or e["phase"] not in ("rolled-back", "aborted") for e in entries):  # `rolled-back`: what that version wrote when it was asked to finish this one
            return None
        if _pointer_tag(deps, lay) != old["tag"] or _man(deps, lay).get("release") != old["rid"] or fs.exists(_update_dir(lay) / "candidate-token"):
            return None
        if fs.exists(dbfile):
            schema = deps.db.schema(dbfile)
            if schema is None or schema > deps.db.known_schema(lay.xd / "releases" / old["tag"]):
                return None
        return begin["id"]
    except (OSError, ValueError, KeyError, TypeError, StopIteration, service_fs.UnsafePath):
        return None


def _drop_empty_mark(cmd, deps) -> None:  # noqa: ANN001
    """Before an update (with or without a tarball) and before a restore: an empty mark names no update, so nothing could ever finish it."""
    lay = cmd.layout(deps)
    if _in_progress(deps, lay) is not None or not deps.fs.exists(_update_dir(lay) / "IN-PROGRESS"):
        return
    jid = _only_marked(deps, lay)
    if jid is None:
        raise cmd.Refused(f"an update is marked in progress, but the mark does not say which one, and it is not certain that nothing was changed. Nothing was started. Look at {_update_dir(lay)} by hand")
    service_fs.d_unlink(deps.fs, _update_dir(lay) / "IN-PROGRESS")
    journal_add(deps, lay, jid, "aborted", reason="it had only made its mark")
    deps.out("The last update was cut off before it changed anything, and what it left is cleared. If crewhub does not run, start it with this:\n    crewhub service start")


def _wrapper_path(lay) -> Path:  # noqa: ANN001
    return lay.home / ".local" / "bin" / "crewhub"


def _wrapper_state(cmd, deps, lay) -> str:  # noqa: ANN001
    """"ours": the `crewhub` command is byte for byte one of the bodies THIS install writes (the form before CL-536, or the current one); "other": a file is there that is anything
    else (marked or not, a link included): never rewritten; "none": nothing is there."""
    path = _wrapper_path(lay)
    try:
        text = deps.fs.read_bytes(path, 1 << 16).decode("utf-8", "replace")
    except FileNotFoundError:
        return "none"
    except (OSError, service_fs.UnsafePath):
        return "other"
    return "ours" if cmd.wrapper_is_ours(lay.xd, lay.xs, lay.xc, text) else "other"


def _wrapper_is_ours(cmd, deps, lay) -> bool:  # noqa: ANN001
    return _wrapper_state(cmd, deps, lay) == "ours"


def _support_paths(cmd, deps, lay) -> list[Path]:  # noqa: ANN001
    """The stable support files this program wrote at install and keeps in step with the active release: the launcher and its siblings in XD/bin, our unit files, and the `crewhub` command when it is ours."""
    wrapper = [_wrapper_path(lay)] if _wrapper_is_ours(cmd, deps, lay) else []
    return [lay.xd / "bin" / dest for _src, dest, _mode in cmd.BIN_FILES] + [lay.units / name for name in _our_units(cmd, deps, lay)] + wrapper


def _missing_units(cmd, deps, lay) -> list[str]:  # noqa: ANN001
    """CL-776: the units (macOS: agents) of this program's list that have NO file at their path: an install made before a unit was added to the list (the lane watch). Only an
    absent path counts: a file of that name that is not ours is never replaced (it is left alone and named), and a path behind a link is not looked into."""
    out = []
    for name in lay.names.units:
        try:
            if deps.fs.lstat(lay.units / name) is None:
                out.append(name)
        except (OSError, service_fs.UnsafePath):
            continue
    return out


def _placed(deps, lay, jid: str) -> list[str]:  # noqa: ANN001
    """CL-776: the units update `jid` placed, from its journal (`units-placed`, written BEFORE the files): what a run after a cut still has to enable."""
    names: list[str] = []
    for entry in journal_all(deps, lay):
        if entry["id"] == jid and entry.get("phase") == "units-placed" and isinstance(entry.get("units"), list):
            names += [u for u in entry["units"] if isinstance(u, str) and u not in names]
    return names


def _check_support(cmd, deps, lay, release: Path, port: int) -> None:  # noqa: ANN001
    """Before anything is stopped: the new release carries every support file and its unit files are in the expected form (a release that cannot be installed whole is refused)."""
    for src_name, _dest, _mode in cmd.BIN_FILES:
        if not deps.fs.exists(release / "clients" / src_name):
            raise cmd.Refused(f"the release has no clients/{src_name}")
    try:
        cmd._units_text(release, lay, port, lambda path: deps.fs.read_bytes(path).decode("utf-8", "replace"))  # noqa: SLF001 - raises Refused for a unit not in the expected form
    except cmd.Refused as exc:
        if "has no" not in str(exc):
            raise
        # CL-776 (the coordinator's Q5): a release older than one of this install's units (the lane watch) is refused before anything is stopped; going back is a restore
        raise cmd.Refused(
            f"{exc}: it is older than this install, and an update never goes back to an older release. Nothing was stopped or changed;"
            " to go back, `crewhub service restore <the snapshot an update made>` puts the previous release back"
        ) from None


def _install_support(cmd, deps, lay, new_tag: str, port: int, place: list[str] | tuple[str, ...] = ()) -> None:  # noqa: ANN001
    """After the flip and before anything starts: the launcher (XD/bin) and its siblings, and our unit files, are the NEW release's, each replaced durably (written beside, fsynced, renamed,
    the folder fsynced) only when they differ. Idempotent: the recovery of an update that was cut runs it again. A file that is ALREADY the new one is not taken as done: an earlier run
    may have been cut after the rename and before the sync (the kill left it in the cache only), so it is fsynced again together with its folder. Units that are not ours are never
    written. Systemd is told to re-read by `_units_start`, unconditionally, before anything is started."""
    fs = deps.fs
    release = lay.xd / "releases" / new_tag
    for src_name, dest_name, mode in cmd.BIN_FILES:
        data = fs.read_bytes(release / "clients" / src_name, 1 << 26)
        dest = lay.xd / "bin" / dest_name
        if fs.exists(dest) and fs.read_bytes(dest, 1 << 26) == data:
            service_fs.d_sync(fs, dest)  # already there is not yet durable
        else:
            service_fs.d_replace(fs, dest, data, mode)
    texts = cmd._units_text(release, lay, port, lambda path: fs.read_bytes(path).decode("utf-8", "replace"))  # noqa: SLF001
    removable, left = service_fs.leftover_temps(fs, lay.units, lay.names.units)  # CL-785: what a cut in an earlier placing left behind, looked at BEFORE this run places anything (an orphan is one only while no unit is there)
    for path, st in removable:
        if fs.remove_if(path, st, None, None, False) == "deleted":
            deps.out(f"removed {path}, a temporary name an interrupted update left")
        else:
            deps.out(f"left in place: {path} (it changed while it was looked at)")
    for line in left:
        deps.out(f"left in place: {line}")
    if removable:
        fs.fsync_dir(lay.units)
    for name in place:  # CL-776: a unit of the list that had no file (`_missing_units`, recorded in the journal first); placed only where nothing is, in one step (Sol r1 on #1712)
        if not service_fs.d_place(fs, lay.units / name, texts[name].encode(), 0o644):  # a file appeared at that name since `_missing_units` looked: never ours
            deps.out(f"the unit file {name} that this update was to add is already there and this install did not write it: it is left alone")
    for name in _our_units(cmd, deps, lay):
        wanted = texts[name].encode()
        dest = lay.units / name
        if fs.read_bytes(dest, 1 << 20) == wanted:
            service_fs.d_sync(fs, dest)  # already there is not yet durable
        else:
            service_fs.d_replace(fs, dest, wanted, 0o644)
    _refresh_wrapper(cmd, deps, lay)


def _refresh_wrapper(cmd, deps, lay) -> str:  # noqa: ANN001
    """CL-536: the `crewhub` command, by the EXACT-BYTES rule: it is rewritten only when its whole content is one of the bodies this install writes (the form before CL-536, or the current one); any
    other file is left alone with one line. Returns "refreshed" (it was an older body and is the current one now), "current" (nothing to change), "left" (not this install's) or "none" (no file)."""
    fs = deps.fs
    state = _wrapper_state(cmd, deps, lay)
    if state == "other":
        deps.out(cmd.wrapper_left_alone(lay.xd))
        return "left"
    if state == "none":
        return "none"
    wrapper, body = _wrapper_path(lay), cmd.wrapper_body(lay.xd, lay.xs, lay.xc).encode()
    seen, before = fs.read_bytes(wrapper, 1 << 16), fs.lstat(wrapper)
    if seen == body:
        service_fs.d_sync(fs, wrapper)
        return "current"
    if fs.lstat(wrapper) != before or fs.read_bytes(wrapper, 1 << 16) != seen:  # right before the atomic replace: the file is still exactly the one that was judged
        deps.out(cmd.wrapper_left_alone(lay.xd))
        return "left"
    service_fs.d_replace(fs, wrapper, body, 0o755)
    return "refreshed"


def _sync_wrapper_inventory(cmd, deps, lay) -> bool:  # noqa: ANN001
    """The inventory's entry for the `crewhub` command (ONLY that one: another file's entry is never adopted) and the manifest's hash of the inventory, brought up to date whenever the command is
    this install's own (old or new body), also when no rewrite was needed: a run that was cut after the rewrite and before this write is repaired by the next one. The file is written first, the
    hash after, so a cut leaves a file that is this install's own with a stale entry, which this finds. True when something was written."""
    if not _wrapper_is_ours(cmd, deps, lay):
        return False
    try:
        inv = json.loads(deps.fs.read_bytes(lay.xc / cmd.INVENTORY))
    except (OSError, ValueError, service_fs.UnsafePath):
        return False
    path, digest = str(_wrapper_path(lay)), deps.fs.sha256(_wrapper_path(lay))
    entries = inv.get("files", [])
    if any(f.get("path") == path and f.get("sha256") == digest for f in entries):
        manifest = _man(deps, lay)
        if manifest.get("inventory_sha256") == hashlib.sha256(deps.fs.read_bytes(lay.xc / cmd.INVENTORY)).hexdigest():
            return False
    else:
        inv["files"] = [f for f in entries if f.get("path") != path] + [{"path": path, "sha256": digest}]
    data = json.dumps(inv, indent=1).encode()
    service_fs.d_replace(deps.fs, lay.xc / cmd.INVENTORY, data, 0o600)
    manifest = _man(deps, lay)
    manifest["inventory_sha256"] = hashlib.sha256(data).hexdigest()
    _man_write(deps, lay, manifest)
    return True


def _register_release(cmd, deps, lay, tag: str, tree: str) -> None:  # noqa: ANN001
    """Add the staged release to the inventory (idempotent), refresh the hash of every support file the update keeps in step, and refresh the hash the manifest holds of the inventory; all replaced durably."""
    try:
        inv = json.loads(deps.fs.read_bytes(lay.xc / cmd.INVENTORY))
    except (OSError, ValueError, service_fs.UnsafePath):
        return
    inv.setdefault("releases", {})[tag] = tree
    try:  # CL-548: the environment hash of the staged release, which uninstall checks the release by (made by the build moments ago)
        inv.setdefault("venvs", {})[tag] = json.loads(deps.fs.read_bytes(lay.xd / "releases" / tag / ".venv-ok", 1 << 16))["venv_sha256"]
    except (OSError, ValueError, KeyError, TypeError, service_fs.UnsafePath):
        pass
    for path in _support_paths(cmd, deps, lay):
        if deps.fs.exists(path):
            inv["files"] = [f for f in inv.get("files", []) if f.get("path") != str(path)] + [{"path": str(path), "sha256": deps.fs.sha256(path)}]
    data = json.dumps(inv, indent=1).encode()
    service_fs.d_replace(deps.fs, lay.xc / cmd.INVENTORY, data, 0o600)
    manifest = _man(deps, lay)
    manifest["inventory_sha256"] = hashlib.sha256(data).hexdigest()
    _man_write(deps, lay, manifest)


def _finish_forward(cmd, deps, lay, jid: str, begin: dict, lock) -> bool:  # noqa: ANN001
    """The pointer names the NEW release: complete the update. No restore here, ever. True only when the units are running; a failed start leaves the journal
    without a terminal line, so the next run retries it (`pending_start`)."""
    new = begin["new"]
    _drop_token(deps, lay)
    missing = _missing_units(cmd, deps, lay)
    if missing:  # CL-776: recorded BEFORE the files are written, so a run after a cut still enables them
        journal_add(deps, lay, jid, "units-placed", units=missing)
    step(deps, "units-placed-journaled")
    _install_support(cmd, deps, lay, new["tag"], _man(deps, lay)["port"], place=missing)
    step(deps, "support-installed")
    manifest = _man(deps, lay)
    manifest["release"], manifest["previous"] = new["rid"], begin["old"]["rid"]
    manifest.pop("next", None)
    _man_write(deps, lay, manifest)
    _register_release(cmd, deps, lay, new["tag"], new["tree"])
    step(deps, "manifest-updated")
    service_fs.d_unlink(deps.fs, _update_dir(lay) / "IN-PROGRESS")
    step(deps, "in-progress-removed")
    if lock is not None:
        deps.release_lock(lock)
    started = _units_start(cmd, deps, lay, _placed(deps, lay, jid))
    step(deps, "units-started")
    if not started:
        deps.out(f"RED: release {new['rid']} is committed but systemd could not start the service; `crewhub service update` (no argument) or `crewhub service start` tries again")
        return False
    if not _answers(cmd, deps, lay, new["rid"]):
        deps.out(f"RED: the new release {new['rid']} was committed but does not answer yet; nothing is rolled back automatically: see `crewhub service status`/`logs`, fix forward, or `crewhub service restore`")
        return False
    journal_add(deps, lay, jid, "done")
    deps.out(f"crewhub is now release {new['rid']} (started)")
    return True


def _resume_old(cmd, deps, lay, jid: str, begin: dict, lock, *, restore_from: Path | None, reason: str) -> bool:  # noqa: ANN001
    """The OLD release stays (or comes back): restore the snapshot first if the migration had been reached, then clear IN-PROGRESS and start."""
    if restore_from is not None:
        src = service_restore.inspect_source(deps.fs, deps.db, restore_from, deps.db.known_schema(lay.xd / "releases" / begin["old"]["tag"]))
        put_back = functools.partial(service_restore.apply, deps.fs, deps.db, lay.xs, now=deps.now(), checkpoint=deps.checkpoint)
        try:
            aside = put_back(src)
        except service_restore.RestoreRefused as exc:  # nothing was replaced. An update changes only the database, so the files may stay where they are
            if not src.has_uploads:
                raise
            aside = put_back(dataclasses.replace(src, has_uploads=False))
            deps.out(f"only the database was put back, the uploaded files were not touched ({exc})")
        deps.out(f"the snapshot is back; what it replaced is in {aside}")
    _drop_token(deps, lay)
    manifest = _man(deps, lay)
    manifest["release"] = begin["old"]["rid"]
    manifest.pop("next", None)
    _man_write(deps, lay, manifest)
    step(deps, "recover-old-manifest")
    service_fs.d_unlink(deps.fs, _update_dir(lay) / "IN-PROGRESS")
    step(deps, "recover-old-in-progress-removed")
    if lock is not None:
        deps.release_lock(lock)
    started = _units_start(cmd, deps, lay)
    step(deps, "recover-old-units-started")
    if not started:
        deps.out(f"RED: the old release {begin['old']['rid']} is back ({reason}) but systemd could not start the service; `crewhub service update` (no argument) or `crewhub service start` tries again")
        return False
    if not _answers(cmd, deps, lay, begin["old"]["rid"]):  # systemd said started: that proves nothing; the old release must ANSWER
        deps.out(DOWN)
        return False
    journal_add(deps, lay, jid, "rolled-back", reason=reason)
    deps.out(f"the old release {begin['old']['rid']} is running again ({reason})")
    return True


def pending_start(cmd, deps, lay) -> bool | None:  # noqa: ANN001
    """The last window: the update (or its recovery) removed IN-PROGRESS but died before it started the units, or systemd refused the start. The journal has no terminal
    line: start them now. None = nothing pending; True = started (journal closed); False = still not started (RED, the journal stays open for the next run)."""
    if _in_progress(deps, lay) is not None:
        return None
    entries = journal_all(deps, lay)
    if not entries:
        return None
    last_id = next((e["id"] for e in reversed(entries) if e.get("phase") == "begin"), None)  # the last update that got as far as stopping the service
    if last_id is None:
        return None
    mine = [e for e in entries if e["id"] == last_id]
    if mine[-1].get("phase") in TERMINAL:
        return None
    tag = _pointer_tag(deps, lay)
    begin = next(e for e in mine if e.get("phase") == "begin")
    if tag is None:
        return None
    if not _units_start(cmd, deps, lay, _placed(deps, lay, last_id)):
        deps.out("RED: an update had finished but the service is not started, and systemd could not start it now: see `crewhub service status` and `logs`")
        return False
    if not _answers(cmd, deps, lay, _man(deps, lay)["release"]):
        deps.out("RED: the service was started but does not answer: crewhub is stopped or not ready. See `crewhub service status` and `crewhub service logs`.")
        return False
    journal_add(deps, lay, last_id, "done" if tag == begin.get("new", {}).get("tag") else "rolled-back", reason="the units were started by the next run")
    deps.out("an update had finished but the service was not started: it is started now")
    return True


# ------------------------------------------------------------------------------------------------------------------------------ update --latest
TAG_RE = re.compile(r"v?[0-9][A-Za-z0-9._-]{0,40}")
LATEST_MAX, TARBALL_MAX, SUMS_MAX, SIG_MAX = 100, 700_000_000, 100_000, 2000  # the bootstrap's size caps


def _release_base(cmd, deps) -> str:  # noqa: ANN001
    """The download address, by the bootstrap's rule: https; plain http only to this computer (a mirror under test); no user, no path tricks."""
    from urllib.parse import urlsplit

    base = str(deps.release_base).rstrip("/")
    try:
        parts = urlsplit(base)
        host = parts.hostname
        port_ok = parts.port is None or 0 < parts.port < 65536
    except ValueError:
        raise cmd.Refused("the download address is not usable") from None
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if not host or not port_ok or parts.username or parts.password or parts.path or parts.query or parts.fragment or not (parts.scheme == "https" or (parts.scheme == "http" and loopback)):
        raise cmd.Refused("the download address must be https (plain http only to this computer)")
    return base


def _fetch_latest(cmd, deps, lay, manifest: dict) -> tuple[Path, Path] | None:  # noqa: ANN001
    """`crewhub service update --latest`: read /releases/latest, say 'already on <tag>' (None) when it is the installed one, refuse an older one, else fetch that tag's tarball,
    SHA256SUMS and signature into a private folder under XS/update and return (the tarball, the folder). Nothing is verified HERE: the update road does it on these files, before anything is
    stopped (the pinned key's signature, the digest, the members, no downgrade). On a failure the folder is removed (by its own file names) and one sentence is the answer."""
    fs, base = deps.fs, _release_base(cmd, deps)
    if not fs.exists(_update_dir(lay)):
        service_fs.d_mkdir(fs, _update_dir(lay))
    folder = _update_dir(lay) / f"latest-{secrets.token_hex(8)}"
    service_fs.d_mkdir(fs, folder)
    try:
        deps.download(fs, f"{base}/releases/latest", folder / "latest", LATEST_MAX)
        words = fs.read_bytes(folder / "latest", LATEST_MAX + 1).decode("utf-8", "replace").split()
        fs.unlink(folder / "latest")
        tag = words[0] if words else ""
        if not TAG_RE.fullmatch(tag):
            raise cmd.Refused("the release list does not name a release: nothing was changed")
        installed = manifest["release"].split("+", 1)[0]
        if tag == installed:
            _remove_assets(fs, folder)
            # the same release: the install's own files are still refreshed (an update run by an OLDER release's code did not rewrite what a newer one does), by the exact-bytes rule
            done = _refresh_wrapper(cmd, deps, lay)
            fixed = _sync_wrapper_inventory(cmd, deps, lay) if done in ("refreshed", "current") else False
            if done == "refreshed":
                deps.out(f"already on {tag}; refreshed: the `crewhub` command (it names this install's socket and keys folder now; no restart is needed)")
            elif fixed:
                deps.out(f"already on {tag}; refreshed: the install's record of the `crewhub` command")
            else:
                deps.out(f"already on {tag}; nothing needed a refresh")
            return None
        if _tag_key(tag) <= _tag_key(installed):
            raise cmd.Refused(f"the latest release {tag} is not newer than the installed {installed}: a downgrade is a restore, not an update; nothing was changed")
        name = f"crewhub-loops-{tag}.tar.gz"
        for fname, cap in ((name, TARBALL_MAX), ("SHA256SUMS", SUMS_MAX), ("SHA256SUMS.minisig", SIG_MAX)):
            deps.download(fs, f"{base}/releases/{tag}/{fname}", folder / fname, cap)
        return folder / name, folder
    except BaseException:
        _remove_assets(fs, folder)
        raise


# ------------------------------------------------------------------------------------------------------------------------------ update
PLUGIN_CHECK = "crewhub-plugin-check: "  # how the check begins each of its lines
PLUGIN_CHECK_S = 120
# what its exit codes 4 and 5 say; every other one (a database it cannot read, a newer one, a Python that fails) is not about a plugin
PLUGIN_CHECK_SAYS = {4: "the new release would not start here", 5: "the new release would not run every plugin"}
UNTOUCHED = "The old release and its data were not touched."  # not "still runs": the update can be asked for while the service is stopped


def _plugin_formats(deps, folder: Path) -> dict[str, int | None]:  # noqa: ANN001
    """The plugins in a release's `plugins/`: id and `sdk` (None: it could not be read). A folder without a `plugin.json` is no plugin (`intake` ships only its tables)."""
    fs = deps.fs
    out: dict[str, int | None] = {}
    for name in sorted(fs.listdir(folder)) if fs.exists(folder) else []:
        if name.startswith((".", "_")) or not fs.is_dir(folder / name) or not fs.exists(folder / name / "plugin.json"):
            continue
        try:
            sdk = json.loads(fs.read_bytes(folder / name / "plugin.json", 1 << 16)).get("sdk")
        except (OSError, ValueError, AttributeError, service_fs.UnsafePath):
            sdk = None
        out[name] = sdk if type(sdk) is int else None
    return out


def _check_installed_plugins(cmd, deps, lay, release: Path, accepted: list[str]) -> list[str]:  # noqa: ANN001
    """CL-937: a plugin in the installed version that the new one does not have would be gone after the update. Named, before the build and before anything stops; the person can go on
    with `--leave-out`. Returns the ids that are left behind. The plugins that ARE in the new version are for `_check_plugins`."""
    old = lay.xd / "releases" / (_pointer_tag(deps, lay) or "")
    have, new = _plugin_formats(deps, old / "plugins"), _plugin_formats(deps, release / "plugins")
    newest = max((sdk for sdk in new.values() if sdk is not None), default=0)
    gone = {name: sdk for name, sdk in have.items() if name not in new}
    for name in accepted:
        if name not in gone:
            deps.out(f"plugin {name}: nothing to leave out")
    if not set(gone) - set(accepted):
        return sorted(gone)
    lines = "".join(
        f"\n    {name}: it is not part of the new version" + (f", and it has the old format (sdk {sdk}; the new version uses sdk {newest})" if sdk is not None and sdk < newest else "")
        for name, sdk in gone.items()
    )
    flags = " ".join(f"--leave-out{'=' if name.startswith('-') else ' '}{shlex.quote(name)}" for name in gone)
    raise cmd.Refused(
        f"the update stopped, because these plugins would no longer run after it:{lines}\n"
        f"What happens to the data: it stays in the database (tables, project switches, secrets). The plugin's own folder stays in {old / 'plugins'}.\n"
        "What the maker of the plugin must do: make it for the new version (docs/plugins.md, section 12). This installation cannot take a plugin of your own;"
        " an installation from source can (docs/install-source.md).\n"
        f"To go on without: run the same update again with {flags}\n{UNTOUCHED}"
    )


def _check_plugins(cmd, deps, lay, release: Path) -> None:  # noqa: ANN001
    """CL-915: ask the NEW release, with its own python, which plugin it would not run, while the old one still serves. It reads the live database read-only and runs no plugin. Anything
    but a clean answer refuses the update: after the migration there is no way back but a restore. No database yet: nothing is kept, and the plugins themselves are still judged.
    `-I -B`: the caller's environment does not count, and nothing is written into the release (its tree was hashed)."""
    dbfile = lay.xs / "state" / "crewhub.db"
    database = ["--db", str(dbfile)] if deps.fs.exists(dbfile) else ["--no-database"]
    argv = [str(release / ".venv" / "bin" / "python"), "-I", "-B", "-m", "crewhub_loops.plugins.check", "--no-offer", "--plugins", str(release / "plugins"), *database]
    env = {"HOME": str(lay.home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    try:
        done = deps.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=PLUGIN_CHECK_S, check=False)
    except (OSError, subprocess.SubprocessError):
        raise cmd.Refused(f"the update is refused, because the new release could not check the plugins. {UNTOUCHED}") from None
    said = [line.removeprefix(PLUGIN_CHECK) for line in f"{done.stdout}\n{done.stderr}".splitlines() if line.startswith(PLUGIN_CHECK)]
    if done.returncode != 0:
        why = "".join(f"\n    {line}" for line in said) or f" its check of the plugins ended with exit code {done.returncode}"
        what = PLUGIN_CHECK_SAYS.get(done.returncode, "the new release could not check the plugins")
        raise cmd.Refused(f"the update is refused, because {what}:{why}\n{UNTOUCHED}")
    for line in said:
        deps.out(line)


@contextlib.contextmanager
def _only_one(cmd, deps):  # noqa: ANN001, ANN202
    """CL-927: the lock for the WHOLE of an update or a restore. Without it a second update took over the folder of one that stood still, and the first then cleaned up what had
    become the active release. The owner lock cannot do this: the running server holds it while an update prepares.
    A file system that cannot lock a folder does not close the road (somebody there updates today, and must be able to finish an interrupted update): it is said, and `_remove_release`
    still looks at the pointer. Yields the descriptor for the children that must keep the lock, or None."""
    held = None
    try:
        folder = cmd.layout(deps).xd / "releases"
        try:
            held = deps.fs.lock_folder(folder)
        except service_fs.LockRefused:
            deps.sleep(0.2)  # `status` holds it for an instant to look (`running`): one more try
            held = deps.fs.lock_folder(folder)
    except FileNotFoundError:
        raise cmd.Refused("crewhub is not installed here (`crewhub service install`)") from None
    except service_fs.LockRefused:
        raise cmd.Refused(
            "another update or restore of crewhub is running. Wait until it is done, then look with `crewhub service status`. If you stopped one with Ctrl-Z, go on with it (`fg`) or"
            " end it. This command changed nothing."
        ) from None
    except service_fs.UnsafePath:
        raise cmd.Refused("the `releases` folder of this install is a link or not a folder: put the real folder back in its place. Nothing was changed") from None
    except OSError as exc:
        if exc.errno not in service_fs.NO_FOLDER_LOCK:
            raise cmd.Refused(f"the `releases` folder of this install could not be locked ({type(exc).__name__}). Nothing was changed") from None
        deps.out("crewhub's `releases` folder cannot be locked (probably a network disk), so make sure that no other update or restore runs. Going on.")
    try:
        yield None if held is None else held.fd
    finally:
        if held is not None:
            held.close()


def running(deps, lay) -> bool:  # noqa: ANN001
    """Does an update or a restore hold its lock right now? Asked with a shared lock, held for an instant."""
    try:
        deps.fs.lock_folder(lay.xd / "releases", shared=True).close()
    except service_fs.LockRefused:
        return True
    except (OSError, service_fs.UnsafePath):
        pass  # no folder, or one that cannot be locked: nothing is known
    return False


def cmd_update(cmd, deps, args: argparse.Namespace) -> int:  # noqa: ANN001
    with _only_one(cmd, deps) as held:
        _drop_empty_mark(cmd, deps)
        _put_right(deps, cmd.layout(deps))
        return _update(cmd, deps, args, held)


def _update(cmd, deps, args: argparse.Namespace, held: int | None) -> int:  # noqa: ANN001
    if getattr(args, "latest", False):
        if args.tarball is not None:
            raise cmd.Refused("give either a tarball or --latest, not both")
        lay = cmd.layout(deps)
        manifest = _man(deps, lay)
        if not manifest.get("install_id") or not deps.fs.exists(lay.xd / "bin" / "crewhub-launch"):
            raise cmd.Refused("crewhub is not installed here (`crewhub service install`)")
        if _in_progress(deps, lay) is not None or deps.fs.exists(_update_dir(lay) / "IN-PROGRESS"):
            raise cmd.Refused("an update is in progress or was interrupted: finish it with this (no argument):\n    crewhub service update")
        got = _fetch_latest(cmd, deps, lay, manifest)
        if got is None:
            return cmd.EXIT_OK
        tarball, folder = got
        try:
            return _update(cmd, deps, argparse.Namespace(tarball=str(tarball), latest=False, leave_out=getattr(args, "leave_out", None)), held)
        finally:
            _remove_assets(deps.fs, folder)  # the three downloaded files by their own names, then the folder
    lay = cmd.layout(deps)
    manifest = _man(deps, lay)
    if not manifest.get("install_id") or not deps.fs.exists(lay.xd / "bin" / "crewhub-launch"):
        raise cmd.Refused("crewhub is not installed here (`crewhub service install`)")
    jid_open = _in_progress(deps, lay)
    if args.tarball is None:
        if jid_open is None:
            pending = pending_start(cmd, deps, lay)
            if pending is not None:
                return cmd.EXIT_OK if pending else cmd.EXIT_RED
            deps.out("no update is in progress: nothing to do")
            return cmd.EXIT_OK
        return recover(cmd, deps, lay, manifest, jid_open)
    if jid_open is not None or deps.fs.exists(_update_dir(lay) / "IN-PROGRESS"):
        raise cmd.Refused("an update is in progress or was interrupted: finish it with this (no argument):\n    crewhub service update")
    tarball = _absolute(deps, args.tarball)
    tag = tarball.name.removeprefix("crewhub-loops-").removesuffix(".tar.gz")
    old_rid = manifest["release"]
    if _tag_key(tag) <= _tag_key(old_rid.split("+", 1)[0]):
        raise cmd.Refused(f"{tag} is not newer than the installed {old_rid.split('+', 1)[0]}: a downgrade is a restore, not an update")
    waits = deps.ran_before(lay, lay.xd / "releases" / old_rid.split("+", 1)[0])
    if waits:  # CL-962: with nothing to back up and nothing to migrate
        raise cmd.Refused(f"there is no database to update; nothing was changed. {waits}")
    uv = deps.which("uv")
    if uv is None:
        raise cmd.Refused("uv is needed to make the release's environment")
    new_rel = lay.xd / "releases" / tag
    fs = deps.fs
    if fs.exists(new_rel):
        _move_aside(cmd, deps, lay, tag, manifest)
    jid = secrets.token_hex(8)
    if not fs.exists(_update_dir(lay)):
        service_fs.d_mkdir(fs, _update_dir(lay))
    journal_add(deps, lay, jid, "staging", tag=tag)  # recorded BEFORE the folder is made, so that a cut leaves a leftover this program can recognise as its own
    work = _update_dir(lay) / f"assets-{jid}"
    made_new = False
    stop_deadline = None
    try:
        service_fs.d_mkdir(fs, work)
        verified = service_extract.verify_assets(fs, deps.run, tarball, work, manifest.get("pubkey", ""), deps.minisign)
        service_fs.d_mkdir(fs, new_rel)
        made_new = True
        version, commit = service_extract.extract_release(fs, verified, new_rel, tag)
        _check_support(cmd, deps, lay, new_rel, manifest["port"])
        left_behind = _check_installed_plugins(cmd, deps, lay, new_rel, getattr(args, "leave_out", None) or [])
        deps.build(new_rel, uv, held)
        _check_plugins(cmd, deps, lay, new_rel)
        tree = deps.tree_hash(new_rel)
        service_fs.d_sync_tree(fs, new_rel)  # the built release (venv, .venv-ok, .tree-sha256 included) is durable BEFORE the journal moves on
        if lay.names.darwin:
            # Keep the build outside the shutdown budget. Reject existing conflicts
            # before creating IN-PROGRESS, then recheck before the first bootout.
            stop_deadline = deps.monotonic() + STOP_WAIT_S
            _mac_check_agents(cmd, deps, lay, deadline=stop_deadline)
    except (service_extract.AssetsRefused, cmd.Refused, OSError, service_fs.UnsafePath, service_restore.RestoreRefused) as exc:
        if made_new:
            if _remove_release(deps, lay, tag) and fs.exists(new_rel):  # the old release is still serving: a half-made new one is simply removed
                deps.out(f"The half-made version could not be removed completely: {new_rel}. The next try moves it aside by itself.")
        _remove_assets(fs, work)
        if isinstance(exc, (cmd.Refused, service_extract.AssetsRefused)):
            raise cmd.Refused(str(exc)) from None
        why = getattr(exc, "strerror", None) or type(exc).__name__
        raise cmd.Refused(
            f"the new version could not be put in {lay.xd / 'releases'} ({why}). Nothing else was touched. Look whether the disk has room and whether that folder is yours to write in."
            " Then run the same update again"
        ) from None
    _remove_assets(fs, work)
    new_rid = f"{version}+{commit}"
    step(deps, "staged")

    begin = {"old": {"tag": old_rid.split("+", 1)[0], "rid": old_rid}, "new": {"tag": version, "rid": new_rid, "tree": tree}}
    journal_add(deps, lay, jid, "begin", **begin)
    service_fs.d_replace(fs, _update_dir(lay) / "IN-PROGRESS", (jid + "\n").encode())  # whole or not there: an empty one names no update
    step(deps, "in-progress-written")
    lock = None
    archive_name: str | None = None
    proof_name: str | None = None
    # On a Mac leave IN-PROGRESS for recovery if shutdown cannot be proved.
    # Even restarting the old release would race the outstanding bootout.
    if lay.names.darwin:
        _units_stop(cmd, deps, lay, deadline=stop_deadline)
    try:
        if not lay.names.darwin:
            own = _capture_own(deps, lay)  # who the service IS, read before the stop
            if not _units_stop(cmd, deps, lay):
                raise cmd.Refused("systemd could not stop the service")
        step(deps, "units-stopped")
        journal_add(deps, lay, jid, "stopped")
        if not lay.names.darwin and not _wait_own_gone(deps, lay, own):  # a closing service still holds its port for a moment
            raise cmd.Refused(f"the service did not stop within {STOP_WAIT_S} s: nothing was changed")
        still = deps.ports_open(manifest["port"])
        if still:
            holder = deps.port_holder(still[0])
            who = holder if holder else "a program that could not be named (lsof or ss did not say)"
            raise cmd.Refused(f"port {still[0]} is still held by {who} after this service stopped: it is not this service closing, so nothing is changed")
        step(deps, "ports-closed")
        lock = deps.take_lock(lay.xs / "state", manifest["install_id"], "updater")
        step(deps, "lock-taken")
        journal_add(deps, lay, jid, "locked")
        made = deps.snapshot(lay, version, commit, manifest["install_id"])
        if made is not None:
            archive_name, schema, proof_name = made
        step(deps, "backup-made")
        if made is not None:  # the snapshot is DURABLE (files and the folder's entries) BEFORE the migration is journaled
            for item in (lay.xs / "backup" / archive_name, lay.xs / "backup" / proof_name):
                service_fs.d_sync(fs, item)
            fs.fsync_dir(lay.xs / "backup")
        step(deps, "backup-durable")
        journal_add(deps, lay, jid, "backed-up", archive=archive_name, proof=proof_name)
    except (cmd.Refused, service_backup.BackupFailed, OSError, service_fs.UnsafePath) as exc:
        why = str(exc) if isinstance(exc, (cmd.Refused, service_backup.BackupFailed)) else f"an error stopped the update ({type(exc).__name__})"
        running = _resume_old(cmd, deps, lay, jid, begin, lock, restore_from=None, reason=why)
        _remove_release(deps, lay, tag)
        raise cmd.Refused(f"the update did not start: {why}; " + ("the old release is running again and nothing was changed" if running else DOWN)) from None

    # migrate behind the candidate mode (skipped when there is no database yet: the new release creates it on its first start)
    manifest["next"] = new_rid
    _man_write(deps, lay, manifest)
    if archive_name is not None and proof_name is not None:
        journal_add(deps, lay, jid, "migrating")
        step(deps, "migrating-journaled")
        token = {"v": 1, "journal_id": jid, "updater_pid": os.getpid(), "release_id": new_rid, "tree_sha256": tree, "proof": proof_name}
        service_fs.d_create(fs, _update_dir(lay) / "candidate-token", json.dumps(token).encode())
        step(deps, "token-written")
        code = deps.run_candidate(lay.xd / "bin" / "crewhub-launch", new_rid, lock, held)
        step(deps, "candidate-done")
        dbfile = lay.xs / "state" / "crewhub.db"
        if code != 0 or not deps.db.integrity_ok(dbfile) or deps.db.schema(dbfile) != deps.db.known_schema(new_rel):
            running = _resume_old(cmd, deps, lay, jid, begin, lock, restore_from=lay.xs / "backup" / archive_name, reason="the new release could not migrate the data")
            raise cmd.Refused("the migration failed or the migrated database failed its checks: the old release and the snapshot of its data are back" + ("" if running else ", but systemd could not start it (RED)"))
        step(deps, "migrated-checked")
        journal_add(deps, lay, jid, "migrated")
        step(deps, "migrated-journaled")

    service_fs.d_flip(fs, lay.xd / "current", f"releases/{version}", lambda name: step(deps, name))
    journal_add(deps, lay, jid, "committed")
    step(deps, "committed-journaled")
    # _finish_forward verifies the running release before it records "done".
    finished = _finish_forward(cmd, deps, lay, jid, begin, lock)
    if left_behind:
        deps.out(f"Not running any more, as you asked: {', '.join(left_behind)}. The data stays.")
    return cmd.EXIT_OK if finished else cmd.EXIT_RED


def _aside_name(deps, folder: Path) -> Path:  # noqa: ANN001
    """A free name beside `folder`: in the same parent, because a finished release is read-only and a folder like that cannot be moved to another one."""
    base = f"{folder.name}-aside-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(deps.now()))}"
    names = (base, *(f"{base}-{n}" for n in range(2, 100)))
    return next(folder.with_name(name) for name in names if not deps.fs.exists(folder.with_name(name)))


def _move_aside(cmd, deps, lay, tag: str, manifest: dict) -> None:  # noqa: ANN001
    """CL-948: a folder of the version asked for is there already: from an update that was cut off, or from one that a restore went back from. The journal says that an update made it:
    it is MOVED, never deleted. Never the version the pointer or the manifest names, nor the one before it. Everything else refuses and says what to do by hand."""
    folder = lay.xd / "releases" / tag
    in_use = {_pointer_tag(deps, lay), *(str(manifest.get(key) or "").split("+", 1)[0] for key in ("release", "previous"))}
    if tag in in_use:
        raise cmd.Refused(f"{tag} is the version that runs here, or the one before it, so its folder stays. Nothing was changed. Look with this:\n    crewhub service status")
    aside = _aside_name(deps, folder)
    by_hand = f"Rename it, then run the same update again:\n    mv {shlex.quote(str(folder))} {shlex.quote(str(aside))}"
    if not any(e.get("phase") == "staging" and e.get("tag") == tag for e in journal_all(deps, lay)):
        raise cmd.Refused(f"there is already a folder for {tag}, and no update made it. Nothing was changed. {by_hand}")
    try:
        service_fs.d_move(deps.fs, folder, aside)
    except (OSError, service_fs.UnsafePath):
        raise cmd.Refused(f"there is already a folder for {tag} from an earlier update, and it could not be moved aside. The version that runs was not touched. {by_hand}") from None
    deps.out(f"There was already a folder for {tag} from an earlier update. It is moved to {aside}. You can delete it when the new version works.")


def _remove_release(deps, lay, tag: str) -> bool:  # noqa: ANN001
    """Remove a release folder this program made, but never the ACTIVE one: a second update at the same time can have finished with it while this one stood still
    (CL-915). The pointer is read right before the removal. `_only_one` keeps a second update out; an updater from before that lock does not know it."""
    if _pointer_tag(deps, lay) == tag:
        deps.out(f"{tag} is the active release now, so another update finished it: its folder is kept.")
        return False
    try:
        deps.fs.rmtree(lay.xd / "releases" / tag)
    except (OSError, service_fs.UnsafePath):
        pass  # what is left is moved aside by the next try (`_move_aside`); the answer of this one stays its own reason
    return True


def _remove_assets(fs, work: Path) -> None:  # noqa: ANN001
    """The three copies this run made of the release files, by exact name, and their folder."""
    for name in ("latest", "SHA256SUMS", "SHA256SUMS.minisig"):
        if fs.exists(work / name):
            fs.unlink(work / name)
    for name in fs.listdir(work) if fs.exists(work) else []:
        if name.startswith("crewhub-loops-") and name.endswith(".tar.gz"):
            fs.unlink(work / name)
    if fs.exists(work):
        try:
            fs.rmdir(work)
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------------------------------------ recovery
def recover(cmd, deps, lay, manifest: dict, jid: str) -> int:  # noqa: ANN001
    entries = [e for e in journal_all(deps, lay) if e["id"] == jid]
    begin = next((e for e in entries if e.get("phase") == "begin"), None)
    if begin is None or not isinstance(begin.get("old"), dict) or not isinstance(begin.get("new"), dict):
        raise cmd.Refused("an update is marked in progress but its journal cannot be read: nothing was started; look at XS/update by hand")
    phase = entries[-1].get("phase")
    tag = _pointer_tag(deps, lay)
    old_tag, new_tag = begin["old"]["tag"], begin["new"]["tag"]
    if tag not in (old_tag, new_tag):
        raise cmd.Refused("the release pointer names neither the old nor the new release of this update: nothing was started")
    if not _units_stop(cmd, deps, lay):
        raise cmd.Refused("systemd could not stop the service: nothing was changed")
    step(deps, "recover-stopped")
    lock = deps.take_lock(lay.xs / "state", manifest["install_id"], "updater")
    step(deps, "recover-locked")
    if tag == new_tag:  # writes may exist: the pointer is made durable FIRST, then finish forward; never restore
        deps.fs.fsync_dir(lay.xd)
        step(deps, "recover-pointer-synced")
        new_rel = lay.xd / "releases" / new_tag
        try:
            built = deps.fs.exists(new_rel / ".venv-ok") and deps.fs.exists(new_rel / ".tree-sha256") and deps.tree_hash(new_rel) == begin["new"].get("tree")
        except (OSError, RuntimeError, ValueError, service_fs.UnsafePath):
            built = False
        if not built:  # the release the pointer names lacks its environment proof: nothing is started on it
            deps.release_lock(lock)
            raise cmd.Refused("the new release's environment is incomplete or is not the one that was staged: nothing was started and IN-PROGRESS stays; `crewhub service restore <the update's snapshot>` puts the old release back")
        return cmd.EXIT_OK if _finish_forward(cmd, deps, lay, jid, begin, lock) else cmd.EXIT_RED
    reached = PHASES.index(phase) if phase in PHASES else len(PHASES)  # an unknown phase counts as "reached": restoring is safe when the pointer is old
    snapshot = None
    if reached >= PHASES.index("migrating"):
        backed = next((e for e in entries if e.get("phase") == "backed-up" and e.get("archive")), None)
        if backed is None:
            deps.release_lock(lock)
            raise cmd.Refused("the update had reached the migration but no snapshot is recorded: nothing was started")
        snapshot = lay.xs / "backup" / backed["archive"]
    try:
        started = _resume_old(cmd, deps, lay, jid, begin, lock, restore_from=snapshot, reason="the update was interrupted before its commit")
    except service_restore.RestoreRefused as exc:
        deps.release_lock(lock)
        raise cmd.Refused(f"the snapshot cannot be put back ({exc}): the old release was NOT started and IN-PROGRESS stays") from None
    return cmd.EXIT_OK if started else cmd.EXIT_RED


# ------------------------------------------------------------------------------------------------------------------------------ restore
def _last_committed(deps, lay, manifest: dict) -> tuple[dict, dict] | None:  # noqa: ANN001
    """(the committed entry, the begin entry) of the most recent update that was committed, if any. A cut between the pointer and that entry leaves an update that recovery finished
    without it: then the manifest is the proof (it names the new release only after the pointer moved), and its last entry before that stands in for it."""
    entries = journal_all(deps, lay)
    named = [manifest[key] for key in ("release", "next") if manifest.get(key)]
    for jid in dict.fromkeys(e["id"] for e in reversed(entries)):
        mine = [e for e in entries if e["id"] == jid]
        begin = next((e for e in mine if e.get("phase") == "begin"), None)
        backed = next((e for e in mine if e.get("phase") == "backed-up"), None)
        entry = next((e for e in mine if e.get("phase") == "committed"), None)
        if entry is None and begin is not None and backed is not None and begin["new"]["rid"] in named:
            entry = next(e for e in reversed(mine) if e.get("phase") in ("backed-up", "migrating", "migrated"))
        if entry is not None and begin is not None:
            return entry, {**begin, "archive": backed.get("archive") if backed else None}
    return None


def _settled(manifest: dict, tag: str) -> dict:
    """The manifest once nothing is under way: `release` is the one of its releases that the pointer names (`tag`), and `next` and a `previous` that is that same release are gone."""
    named = (manifest.get(key) for key in ("release", "next", "previous"))
    rid = next((r for r in named if isinstance(r, str) and r.split("+", 1)[0] == tag), manifest["release"])
    kept = {key: value for key, value in manifest.items() if key != "next" and not (key == "previous" and value == rid)}
    return {**kept, "release": rid}


def _put_right(deps, lay) -> None:  # noqa: ANN001
    """Before an update: what a cut-off restore left between the pointer and the manifest. The update writes down the version it comes from, and must be able to go back to it: so the
    pointer names a version that knows the data there is now (else it goes back to the one the restore left), and the manifest names the version the pointer names."""
    fs, manifest, tag = deps.fs, _man(deps, lay), _pointer_tag(deps, lay)
    if tag is None or not manifest.get("release") or fs.exists(_update_dir(lay) / "IN-PROGRESS"):
        return
    if tag == str(manifest.get("previous") or "").split("+", 1)[0]:  # only a restore that went back to it and was cut off leaves this
        left = next((r for r in (manifest["release"], manifest.get("next")) if r and r != manifest["previous"]), None)
        schema = deps.db.schema(lay.xs / "state" / "crewhub.db")
        here = left is not None and fs.exists(lay.xd / "releases" / left.split("+", 1)[0])
        if left and here and schema is not None and schema > deps.db.known_schema(lay.xd / "releases" / tag):
            tag = left.split("+", 1)[0]
            service_fs.d_flip(fs, lay.xd / "current", f"releases/{tag}", lambda _n: None)
    settled = _settled(manifest, tag)
    if settled != manifest:
        _man_write(deps, lay, settled)


def cmd_restore(cmd, deps, args: argparse.Namespace) -> int:  # noqa: ANN001
    with _only_one(cmd, deps):
        _drop_empty_mark(cmd, deps)
        return _restore(cmd, deps, args)


def _uploads_elsewhere(lay, what: str, thing: str, command: str, after: str) -> str:  # noqa: ANN001
    return (
        f"the uploads folder {what}, and a restore cannot move that: nothing was changed. Take only the {thing} away, your files stay where they are:"
        f"\n    {command} {shlex.quote(str(lay.xs / 'uploads'))}\nThen restore again: the files come in an ordinary folder there. {after}"
    )


def _restore(cmd, deps, args: argparse.Namespace) -> int:  # noqa: ANN001
    lay = cmd.layout(deps)
    manifest = _man(deps, lay)
    if not manifest.get("install_id") or not deps.fs.exists(lay.xd / "bin" / "crewhub-launch"):
        raise cmd.Refused("crewhub is not installed here (`crewhub service install`)")
    fs, db = deps.fs, deps.db
    if _in_progress(deps, lay) is not None or fs.exists(_update_dir(lay) / "IN-PROGRESS"):
        raise cmd.Refused("an update is in progress or was interrupted: run this first (no argument):\n    crewhub service update")
    # restore REFUSES while the service runs or anyone holds the lock: it does not stop the service itself
    if deps.unit_state(lay.names.server) in ("active", "activating", "reloading"):
        raise cmd.Refused("the service is running: stop it first (`crewhub service stop`), then restore; nothing was changed")
    tag = _pointer_tag(deps, lay)
    if tag is None:
        raise cmd.Refused("the release pointer is missing")
    try:
        source = service_restore.inspect_source(fs, db, _absolute(deps, args.file), db.known_schema(lay.xd / "releases" / tag))
    except service_restore.RestoreRefused as exc:
        raise cmd.Refused(f"{exc}: nothing was changed") from None
    target = fs.readlink(lay.xs / "uploads")
    if target and source.has_uploads:
        raise cmd.Refused(_uploads_elsewhere(lay, f"is a link to {target}", "link", "unlink", "After that you can move that folder to the other disk, under a new name, and make the link again"))
    mounted = _uploads_elsewhere(lay, "has a disk mounted on it", "disk", "sudo umount", "Do you want them on that disk? Then connect it in another place, move that folder to it, and make the uploads folder a link to it")
    if source.has_uploads and service_restore.mounted_at(lay.xs / "uploads"):
        raise cmd.Refused(mounted)
    committed = _last_committed(deps, lay, manifest)
    prev_tag = str(manifest.get("previous") or "").split("+", 1)[0]
    # The pointer names `previous` only after a restore that went back to it and was cut off: this one finishes it.
    rollback = bool(committed and prev_tag and committed[1].get("archive") and source.path.name == committed[1]["archive"] and tag in (committed[1]["new"]["tag"], prev_tag))
    deps.out(f"restore from {source.path} ({source.kind}, " + (f"database schema {source.schema}" if source.has_db else "uploads only") + ")")
    deps.out("this will MOVE ASIDE (into XS/backup/replaced-<time>/, never deleted): " + ", ".join((["crewhub.db, crewhub.db-journal, crewhub.db-wal, crewhub.db-shm"] if source.has_db else []) + (["the uploads folder"] if source.has_uploads else [])))
    if rollback and committed:
        rows = db.audit_since(lay.xs / "state" / "crewhub.db", committed[0]["at"])
        deps.out(f"this is the snapshot taken before the update to {committed[1]['new']['tag']}: the pointer goes back to {manifest['previous']} and that release is started. {rows} audit rows were written since the update was committed; they are in the database that is moved aside")
    if not deps.isatty():
        raise cmd.Refused(f"restore needs a terminal: run it where you can type the word `{RESTORE_WORD}`; nothing was changed")
    if line := service_restore.files_line(fs, db, lay.xs, source):
        deps.out(line)
    if deps.typed(f"type {RESTORE_WORD} to go on: ").strip() != RESTORE_WORD:
        raise cmd.Refused("the word typed does not match; nothing was changed")
    lock = deps.take_lock(lay.xs / "state", manifest["install_id"], "updater")  # refused when anyone holds it
    was, began = dict(manifest), tag

    def go_back() -> None:
        """Only once the backup is on this disk: a full disk stops it before the manifest or the pointer is touched."""
        nonlocal tag
        if not rollback:
            return
        # First a manifest that allows BOTH releases, then the pointer: whatever a cut or a full disk leaves here, the launcher knows it, and so does the next restore.
        if manifest["release"] != manifest["previous"]:
            manifest["release"], manifest["next"] = manifest["previous"], manifest["release"]
            _man_write(deps, lay, manifest)
        step(deps, "rollback-named")
        service_fs.d_flip(fs, lay.xd / "current", f"releases/{prev_tag}", lambda name: step(deps, f"rollback-{name}"))  # the older program refuses a newer database: restore again
        tag = prev_tag

    try:
        aside = service_restore.apply(fs, db, lay.xs, source, now=deps.now(), checkpoint=deps.checkpoint, staged=go_back)
        settled = _settled(manifest, tag)
        if settled != manifest:
            manifest = settled
            _man_write(deps, lay, manifest)
        if rollback:
            step(deps, "rollback-settled")
    except service_restore.RestoreRefused as exc:
        if (tag, manifest) != (began, was):  # nothing was put back, so the version goes back too, to where it was when this run began
            with contextlib.suppress(OSError):  # a disk that is full now: the manifest still allows both, and the next restore or update puts it right
                service_fs.d_flip(fs, lay.xd / "current", f"releases/{began}", lambda _n: None)
                _man_write(deps, lay, was)
        if isinstance(exc, service_restore.UploadsMounted):
            raise cmd.Refused(mounted) from None
        raise cmd.Refused(f"{exc}: what it replaced (if anything) is in XS/backup/replaced-*; the service stays stopped") from None
    finally:
        deps.release_lock(lock)
    if source.has_db:  # CL-725: the key files of this computer the restored database does not know, by NAME only (service_restore.key_lines)
        for line in service_restore.key_lines(fs, db, lay.xc / "secrets", aside / service_restore.DB, lay.xs / "state" / service_restore.DB):
            deps.out(line)
    if rollback:
        if _units_start(cmd, deps, lay):
            if not _answers(cmd, deps, lay, _man(deps, lay)["release"]):
                deps.out(f"RED: the backup is put back and the release is {manifest['release']} again, but it does not answer: crewhub is stopped or not ready. What it replaced is in {aside}. Start it, then look at it, with these:\n    crewhub service start\n    crewhub service status")
                return cmd.EXIT_RED
            deps.out(f"restored and rolled back to {manifest['release']} (started). What it replaced is in {aside}.")
        else:
            deps.out(f"RED: the backup is put back and the release is {manifest['release']} again, but systemd could not start it. What it replaced is in {aside}. `crewhub service start` tries again.")
            return cmd.EXIT_RED
    else:
        deps.out(f"restored. What it replaced is in {aside}. The service is stopped: `crewhub service start` starts it.")
    return cmd.EXIT_OK
