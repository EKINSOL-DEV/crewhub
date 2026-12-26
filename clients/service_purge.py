"""`crewhub service purge-my-data` (CL-568): the LIST and the DRY RUN (P1), then the delete (P2). Standard library only.

P1, the list: it reads through `deps.fs` (`lstat`, `names`, `read_private` through `service_remove.load`), prints, and returns. Without a terminal (stdin AND stdout)
the command stops there (a dry run, exit 0): no flag and no environment variable stands in for a terminal.

P2, the delete (the owner's answers of 4/12 and the coordinator's of 4/12 and 6/12; design note `cl568-build/p2-design.md`), every step fail-closed:
1. refused before anything else while an update or a cut restore is in flight (`XS/update/IN-PROGRESS`, `state/crewhub.db.restoring`, `uploads.restoring`,
   `uploads.tar.restoring`);
2. the plan is printed; then the full install id is typed, then CONFIRM_WORD (exactly: case and spaces). A wrong answer refuses (exit 6) before anything is stopped;
3. a Docker mount that covers the data folder refuses (as adopt does);
4. every unit of this install is STOPPED, never disabled: the server, the two jobs, the team probe's and the backup's timers and their services (macOS: the five
   agents). The service's own job is then proved gone (the update's proof, at most 30 s), and the owner lock is TAKEN by the identity the plan recorded and held
   to the last delete. Linux: no process of ours may hold a planned file (`/proc`); macOS has no `/proc` and relies on the job's proof and the lock (Q5);
5. the data folder is walked again with the lock held: a file that appeared after the plan is never added (left and named), a planned file that is gone is noted;
6. the keys the running service made for THIS install, only as its own record in the database names them (`service_remove.service_key_items`: the same function
   and checks as `uninstall --purge-data`, road A). A person's keys, `plugin-secrets.key` and every other file of the host watch stay;
7. every planned file is looked at again (kind, device, inode, owner, one link, SIZE) and hashed, with progress; a file rewritten in place with the same size is
   hashed fresh and deleted (Q7: the confirmation names files, not contents);
8. the deletes, each through `fs.remove_if` (kind, inode, one link and the sha256 of step 7, checked right before the unlink), in this order: the database (its
   `-wal` and `-shm` first; the two small records beside it too), the service's keys, adopt.log, the uploads, the backups. Then the folders under the two roots,
   deepest first, each only when empty. A word `remove_if` does not know stops the loop;
9. the report. The service is left STOPPED: the person starts it (`crewhub service start`, which also starts the two timers).

WHAT IS LISTED (the person's data, the four groups of the ticket), from this HOME's layout only: no argument, environment variable or inventory entry adds a path.
- uploads: every plain file under `XS/uploads`, walked;
- backups: every plain file under `XS/backup`, walked (the daily snapshots, the update's snapshots, a restore's `replaced-*` folders, the uploads archives, their sums,
  the `.gate-*` proofs and `last-*.json`: all named as files, none parsed);
- adopt.log: the file `XS/adopt.log`;
- database: the named files in `XS/state`: `crewhub.db`, the write-boundary record `write-boundary.db` and the permission observer's
  record `permission-observer.db` and the counts of the project roles `role-counts.db`, each with its `-wal` and `-shm`; and the empty file `intake-closed` beside them. Also the note `XC/has-run.json`
  that crewhub ran here (CL-962): it goes first, else the service would not start with an empty database.
A file is listed only when it is a plain file owned by this user with ONE hard link. Everything else found under a root is LEFT and NAMED with its reason (a symbolic
link is never followed, a socket, fifo or device, a second hard link, another owner, a folder deeper than MAX_DEPTH or not ours); anything else in `XS/state` (the owner
lock and its marker included) is not the database and stays. The walk refuses as a whole (nothing listed) when a root or a folder on the way is a link, an entry vanishes
while it is read, or it passes MAX_ENTRIES. The plan always COUNTS every file; it only shortens the printing (SHOWN per group, `--all` prints every line).
The folders under the walked roots are counted (P2 removes them when empty); `XS/uploads`, `XS/backup` and `XS/state` themselves stay.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass, field
from pathlib import Path

import service_fs
import service_release
import service_remove

MAX_ENTRIES = service_remove.MAX_ENTRIES
MAX_DEPTH = service_remove.MAX_DEPTH
SHOWN = service_remove.SHOWN
CONFIRM_WORD = "DELETE MY DATA"  # the owner's answer (CL-568, 4/12): typed after the install id, exactly (case and spaces)
DATABASES = service_remove.DATABASES
DATABASE_FILES = tuple(f"{base}{tail}" for base in DATABASES for tail in ("", "-journal", "-wal", "-shm")) + (service_remove.INTAKE_MARK,)
GROUPS = ("uploads", "backups", "adopt.log", "database")
# the delete's order (P2): the database first, so a run cut short leaves a service that starts empty plus files a second run removes, never a database that names
# uploads that are gone; within the database a write-ahead log and its index go before the file they belong to
DELETE_ORDER = ("database", "service key", "adopt.log", "uploads", "backups")
DATABASE_ORDER = (service_release.HAS_RUN,) + tuple(f"{base}{tail}" for base in DATABASES for tail in ("-journal", "-wal", "-shm", "")) + (service_remove.INTAKE_MARK,)
IN_FLIGHT = (  # (relative to XS, what it is): while any of these is there, nothing is stopped or removed
    ("update/IN-PROGRESS", "an update is in progress or was interrupted: finish it first with `crewhub service update`"),
    ("state/crewhub.db.restoring", "a restore was cut short: run `crewhub service restore` again or move its files away first"),
    ("uploads.restoring", "a restore was cut short: run `crewhub service restore` again or move its files away first"),
    ("uploads.tar.restoring", "a restore was cut short: run `crewhub service restore` again or move its files away first"),
)
PROGRESS_EVERY_S = 2.0
LARGE_FILE = 256 * 10**6  # a file this large gets its own line before it is hashed, so a long hash does not look like a hang
REMOVE_WORDS = frozenset({"deleted", "missing", "changed", "not empty"})  # `service_fs.RealFs.remove_if`'s own words; any other stops the loop


class PlanRefused(RuntimeError):
    """The list cannot be made; the message is the one sentence printed (nothing was listed, nothing was removed)."""


@dataclass
class Entry:
    """One file of the person's data, as it was when it was listed: P2 deletes it only if it is still this very file (kind, device, inode, owner, one link)."""

    group: str
    path: Path
    want: service_fs.Stat


@dataclass
class Plan:
    files: list[Entry] = field(default_factory=list)
    folders: list[Path] = field(default_factory=list)  # under the walked roots, deepest first (P2: rmdir when empty)
    folder_stats: dict[Path, service_fs.Stat] = field(default_factory=dict)  # what each folder was at the plan (P2 removes it only if it is still that one)
    stays: list[str] = field(default_factory=list)  # what is found and left, with the reason
    roots: list[Path] = field(default_factory=list)  # the folders looked into (they stay)


def files(n: int) -> str:
    return f"{n} file" if n == 1 else f"{n} files"


def human(size: int) -> str:
    for unit, step in (("GB", 10**9), ("MB", 10**6), ("kB", 10**3)):
        if size >= step:
            return f"{size / step:.1f} {unit}"
    return f"{size} bytes"


def build_plan(fs, lay, uid: int) -> Plan:  # noqa: ANN001
    """The list, read only. Raises PlanRefused (nothing is listed) on a link on the way, an entry that vanishes, or a walk over MAX_ENTRIES."""
    plan = Plan()
    seen = [0]

    def stat_of(path: Path) -> service_fs.Stat | None:
        try:
            return fs.lstat(path)
        except service_fs.UnsafePath:
            raise PlanRefused(f"a symbolic link stands in the way of {path}: nothing was listed, nothing was removed") from None

    def count() -> None:
        seen[0] += 1
        if seen[0] > MAX_ENTRIES:
            raise PlanRefused(f"the data folder holds more than {MAX_ENTRIES} entries: nothing was listed, nothing was removed")

    def keep(group: str, path: Path, st: service_fs.Stat) -> None:
        """A plain file of ours with one link is listed; anything else is left and named with its reason."""
        if st.kind == "link":
            plan.stays.append(f"{path} (a symbolic link: never followed, never deleted)")
        elif st.kind != "file":
            plan.stays.append(f"{path} (not a plain file: a socket, fifo or device is never deleted)")
        elif st.uid != uid:
            plan.stays.append(f"{path} (not owned by you)")
        elif st.nlink != 1:
            plan.stays.append(f"{path} (it has {st.nlink} hard links: deleting one name would not delete the data)")
        else:
            plan.files.append(Entry(group, path, st))

    def walk(group: str, folder: Path, depth: int) -> None:
        try:
            names = fs.names(folder)
        except service_fs.UnsafePath:
            raise PlanRefused(f"a symbolic link stands in the way of {folder}: nothing was listed, nothing was removed") from None
        except FileNotFoundError:
            raise PlanRefused(f"{folder} vanished while the list was made: run it again") from None
        for name in names:
            count()
            path = folder / name
            st = stat_of(path)
            if st is None:
                raise PlanRefused(f"{path} vanished while the list was made: run it again")
            if st.kind != "dir":
                keep(group, path, st)
            elif st.uid != uid:
                plan.stays.append(f"{path} (a folder not owned by you: not looked into)")
            elif depth + 1 > MAX_DEPTH:
                plan.stays.append(f"{path} (deeper than {MAX_DEPTH} folders: not looked into)")
            else:
                walk(group, path, depth + 1)
                plan.folders.append(path)
                plan.folder_stats[path] = st

    for group, root in (("uploads", lay.xs / "uploads"), ("backups", lay.xs / "backup")):
        st = stat_of(root)
        if st is None:
            continue
        if st.kind != "dir":
            raise PlanRefused(f"{root} is not a folder (a link or a file stands there): nothing was listed, nothing was removed")
        if st.uid != uid:
            raise PlanRefused(f"{root} is not owned by you: nothing was listed, nothing was removed")
        plan.roots.append(root)
        walk(group, root, 1)
    log = lay.xs / "adopt.log"
    st = stat_of(log)
    if st is not None:
        keep("adopt.log", log, st)
    state = lay.xs / "state"
    st = stat_of(state)
    if st is not None:
        if st.kind != "dir":
            raise PlanRefused(f"{state} is not a folder (a link or a file stands there): nothing was listed, nothing was removed")
        plan.roots.append(state)
        for name in DATABASE_FILES:
            path = state / name
            fst = stat_of(path)
            if fst is not None:
                keep("database", path, fst)
    away = service_release.database_away(fs, lay.xc, lay.xs)
    if away is not None:
        raise PlanRefused(away)
    note = lay.xc / service_release.HAS_RUN  # CL-962: that crewhub ran here; it goes with the database, and first
    fst = stat_of(note)
    if fst is not None:
        keep("database", note, fst)
    plan.folders.sort(key=lambda p: (-len(p.parts), str(p)))
    return plan


def print_plan(deps, lay, plan: Plan, iid: str, show_all: bool) -> None:  # noqa: ANN001
    out = deps.out
    total = sum(e.want.size for e in plan.files)
    out(f"PURGE MY DATA plan (install {iid}). The delete would remove these {files(len(plan.files))} ({human(total)}, {total} bytes), and only these:")
    for group in GROUPS:
        entries = sorted((e for e in plan.files if e.group == group), key=lambda e: str(e.path))
        size = sum(e.want.size for e in entries)
        out(f"  {group}: {files(len(entries))}, {human(size)} ({size} bytes)")
        shown = entries if show_all else entries[:SHOWN]
        for e in shown:
            out(f"    {e.path} ({human(e.want.size)})")
        rest = entries[len(shown) :]
        if rest:
            out(f"    ... and {len(rest)} more ({human(sum(e.want.size for e in rest))}); --all prints every line")
    if plan.folders:
        out(f"  and the {len(plan.folders)} folders under {lay.xs / 'uploads'} and {lay.xs / 'backup'}, once they are empty (those two folders themselves stay)")
    for line in plan.stays:
        out(f"  stays: {line}")
    planned = {e.path for e in plan.files} | set(plan.folders) | set(plan.roots)
    left = service_remove.unlisted_under(deps.fs, lay.xs, planned)
    if left:
        out(service_remove.NOT_GONE)
        for line in left:
            out(f"  {line}")
    if any(e.path == lay.xs / "state" / "crewhub.db" for e in plan.files):  # the live database only (a backup holds files of that name too)
        out(
            f"  and the key files the running service made in {lay.xc / 'secrets'}, as its own record in this database names them for THIS install: read once the"
            " service is stopped and the lock is held, each checked against its recorded sha256 (a key the record does not name stays, and so does every other file there)"
        )


@dataclass
class Target:
    """One entry the delete will remove: a planned file (with the sha256 taken once the service is stopped), a service key (its recorded sha256) or a folder."""

    group: str
    path: Path
    want: service_fs.Stat
    digest: str | None = None


def in_flight(fs, lay) -> str | None:  # noqa: ANN001
    """The sentence of the first update or cut restore that is in flight, or None. Looked at before anything is stopped or asked."""
    for rel, sentence in IN_FLIGHT:
        try:
            if fs.lstat(lay.xs / rel) is not None:
                return f"{lay.xs / rel} is there: {sentence}; nothing was stopped, nothing was removed"
        except service_fs.UnsafePath:
            return f"a symbolic link stands in the way of {lay.xs / rel}: nothing was stopped, nothing was removed"
    return None


def our_units(fs, lay) -> list[str]:  # noqa: ANN001
    """The units (macOS: agents) of this install that exist as files THIS program wrote (marked), read through `deps.fs`: the only ones the purge stops."""
    out = []
    for name in lay.names.units:
        try:
            text = (fs.peek(lay.units / name, 4096) or b"").decode("utf-8", "replace")
        except (OSError, service_fs.UnsafePath):
            continue
        if text and lay.names.ours(text):
            out.append(name)
    return out


def docker_covers(cmd, deps, lay) -> str | None:  # noqa: ANN001
    """The refusal when a container or volume of the local Docker daemon covers the data folder (adopt's rule), else None. Docker not installed: None."""
    docker = deps.which("docker")
    if docker is None:
        return None
    real_xs = os.path.realpath(lay.xs)
    for label, source in cmd._docker_mounts(deps, docker):
        real = os.path.realpath(source)
        if real == real_xs or real_xs.startswith(real.rstrip("/") + "/") or real.startswith(real_xs.rstrip("/") + "/"):
            return f"{label} covers the data folder ({source}): {cmd.DOCKER_SENTENCE}; nothing was stopped, nothing was removed"
    return None


class Progress:
    """At most one line every PROGRESS_EVERY_S seconds, and one when the group changes; a file over LARGE_FILE gets its own line first. Counts and sizes only."""

    def __init__(self, deps, verb: str, total_files: int, total_bytes: int) -> None:  # noqa: ANN001
        self.deps, self.verb, self.files, self.bytes = deps, verb, total_files, total_bytes
        self.done_files = self.done_bytes = 0
        self.last = deps.monotonic()
        self.group = ""

    def before(self, target: Target) -> None:
        if target.group != self.group:
            self.group = target.group
            self.say()
        if target.want.size >= LARGE_FILE:
            self.deps.out(f"{self.verb} {target.path} ({human(target.want.size)})...")

    def after(self, target: Target) -> None:
        self.done_files += 1
        self.done_bytes += target.want.size
        if self.deps.monotonic() - self.last >= PROGRESS_EVERY_S:
            self.say()

    def say(self) -> None:
        self.last = self.deps.monotonic()
        self.deps.out(f"{self.verb}: {self.done_files:,} of {self.files:,} files, {human(self.done_bytes)} of {human(self.bytes)} ({self.group})")


def _same_file(now: service_fs.Stat | None, want: service_fs.Stat, uid: int, group: str) -> bool:
    """Still the very file the person confirmed: the same kind, device, inode, owner and one link; and (outside review round 1 on #1690, P1 a) the same size AND
    modification time, so a file rewritten in place after the plan stays and is named, whatever its size. The database's six names are the one exemption
    from size and time (identity still holds): the running service writes them until the stop (a clean stop checkpoints the write-ahead log into
    `crewhub.db`, which changes its size and time), and the person confirmed the database by name, not as it was at the plan. Its sha256 is taken here,
    after the stop, and checked again right before it goes. Outside review round 2: every other planned file is looked at with this right before the hash, right
    AFTER the hash (a rewrite during it drops the digest) and right before its delete (look 2, `_still_planned`); the last window, between look 2 and the
    unlink, is remove_if's own identity and sha256 check."""
    same = now is not None and now.kind == "file" and now.inode == want.inode and now.dev == want.dev and now.uid == uid and now.nlink == 1
    return same and (group == "database" or (now.size == want.size and now.mtime_ns == want.mtime_ns))  # type: ignore[union-attr]


# The planned data files that are looked at again right before their delete (look 2). Not the database (exempt from size and time: the person confirmed it
# by name), not the service's keys (their content is pinned by the record's sha256), not the folders (removed only when empty).
LOOKED_AGAIN = ("adopt.log", "uploads", "backups")


def _still_planned(fs, target: Target, uid: int) -> bool:  # noqa: ANN001
    """Look 2: the file is still the plan's, size and modification time included, right before remove_if. The window left between this look and the unlink is
    covered by remove_if's own identity and sha256 check: whatever goes then holds the very bytes the person confirmed and that were hashed."""
    try:
        return _same_file(fs.lstat(target.path), target.want, uid, target.group)
    except (OSError, service_fs.UnsafePath):
        return False


def key_record(deps, live: Path, want: service_fs.Stat) -> list[tuple[str, str, str]] | None | str:  # noqa: ANN001
    """The rows of the service's key record in the live database, or a sentence why it was not read. The database must be a plain file with the plan's device
    and inode right before the read AND right after it (`RealDb.service_key_files` opens it by name through sqlite, which would follow a symbolic link put
    there in between): a swap is caught by the second look and the rows are dropped."""

    def same() -> bool:
        try:
            now = deps.fs.lstat(live)
        except (OSError, service_fs.UnsafePath):
            return False
        return now is not None and now.kind == "file" and (now.dev, now.inode) == (want.dev, want.inode)

    if not same():
        return f"{live} is not the database of the plan any more (checked right before its record was read)"
    try:
        rows = deps.db.service_key_files(live)
    except OSError:
        return "their record could not be read"
    if not same():
        return f"{live} was replaced while its record was read"
    return rows


def run_delete(cmd, deps, lay, manifest: dict, plan: Plan) -> int:  # noqa: ANN001
    """P2, after the plan was printed at a terminal: the two typed answers, the stop and its proof, the lock, the re-walk, the keys, the hash pass, the deletes and
    the report. Every refusal is cmd.Refused (exit 6) and says what was stopped."""
    refused, fs, uid = cmd.Refused, deps.fs, deps.uid()
    iid = manifest["install_id"]
    lock_path = lay.xs / "state" / cmd.LOCK_NAME
    try:
        lock_st = fs.lstat(lock_path)  # AT THE PLAN, before the questions: the lock taken after the stop must be this very file (device and inode)
    except service_fs.UnsafePath:
        raise refused(f"a symbolic link stands in the way of the owner lock ({lock_path}): nothing was stopped, nothing was removed") from None
    total = sum(e.want.size for e in plan.files)
    if deps.typed(f"type the full install id ({iid}) to go on: ").rstrip("\r\n") != iid:  # exact: only a trailing CR or LF is taken off, never a space
        raise refused("the install id typed does not match; nothing was stopped, nothing was removed")
    word = deps.typed(
        f"type {CONFIRM_WORD} to delete the {files(len(plan.files))} ({human(total)}) listed above, the database included. Your backups go too: crewhub service"
        " restore will have nothing to restore. Anything else stops: "
    )
    if word.rstrip("\r\n") != CONFIRM_WORD:
        raise refused(f"that is not {CONFIRM_WORD}; nothing was stopped, nothing was removed")
    covered = docker_covers(cmd, deps, lay)
    if covered is not None:
        raise refused(covered)
    # -- the stop: every unit of this install, never disabled (the person's `crewhub service start` brings them all back, the timers included)
    import service_update

    units = our_units(fs, lay)
    own = service_update._capture_own(deps, lay)  # BEFORE the stop: once the job is unloaded nothing names its process any more
    stopped = " (the service was stopped and is left stopped: `crewhub service start` runs it again)"
    if units:
        done = cmd.systemctl(deps, "stop", *units, strict=True)
        if done.returncode != 0:
            raise refused(f"{'launchd' if lay.names.darwin else 'systemd'} could not stop the service: nothing was removed (some units may be stopped; `crewhub service status` shows which)")
    if not service_update._wait_own_gone(deps, lay, own):
        raise refused("the service's own process is still there after the stop: nothing was removed" + stopped)
    try:
        lock = fs.take_lock(lock_path, uid, None if lock_st is None else (lock_st.dev, lock_st.inode))
    except service_fs.LockRefused as exc:
        raise refused(f"{exc}: nothing was removed" + stopped) from None
    except service_fs.UnsafePath as exc:
        raise refused(f"a symbolic link stands in the way of the owner lock ({exc}): nothing was removed" + stopped) from None
    left: list[str] = []
    deleted: dict[str, list[Target]] = {}
    stopped_early = ""
    try:
        if not lay.names.darwin:  # Linux: no process of ours may still hold a planned file or a root (a stuck backup, a decode worker); macOS: the job's proof and the lock (Q5)
            holders = [pid for pid in deps.proc_holders([e.path for e in plan.files] + plan.roots) if pid != os.getpid()]
            if holders:
                raise refused(f"a process of yours still has a file of your data open (pid {holders[0]}): nothing was removed" + stopped)
        busy = in_flight(fs, lay)  # again, with the lock held: an update or a restore may have started while the questions waited
        if busy is not None:
            raise refused(busy.replace("nothing was stopped, nothing was removed", "nothing was removed") + stopped)
        # -- the re-walk, with the lock held: the plan stays the one confirmed
        try:
            again = build_plan(fs, lay, uid)
        except PlanRefused as exc:
            raise refused(str(exc) + stopped) from None
        confirmed = {e.path for e in plan.files}
        left += [f"{e.path} (it appeared after the plan: never added)" for e in again.files if e.path not in confirmed]
        gone: list[Path] = []
        targets = [Target(e.group, e.path, e.want) for e in plan.files]  # each is judged again in the hash pass: gone, changed, or the very file
        # -- the hash pass: each planned file must still be the very file of the plan (size included), then its sha256 is what the delete checks
        order = {g: i for i, g in enumerate(DELETE_ORDER)}
        db_rank = {name: i for i, name in enumerate(DATABASE_ORDER)}
        targets.sort(key=lambda t: (order[t.group], db_rank.get(t.path.name, 0) if t.group == "database" else 0, str(t.path)))
        hashing = Progress(deps, "hashing", len(targets), sum(t.want.size for t in targets))
        ready: list[Target] = []
        for target in targets:
            hashing.before(target)
            try:
                now = fs.lstat(target.path)
                target.digest = fs.digest(target.path) if _same_file(now, target.want, uid, target.group) else None
                if target.digest is not None:  # look 1 (outside review round 2): right AFTER the hash it must still pass, or the digest may hold a rewrite made during it
                    now = fs.lstat(target.path)
                    if not _same_file(now, target.want, uid, target.group):
                        target.digest = None
            except (OSError, service_fs.UnsafePath):
                now, target.digest = target.want, None
            hashing.after(target)
            if now is None:
                gone.append(target.path)
            elif target.digest is None:
                left.append(f"{target.path} (it changed since the plan: another file, another owner, a second link, another size or written again)")
            else:
                ready.append(target)
        hashing.say()
        # -- the service's own keys (road A): only as its record in the LIVE database names them for THIS install, each with its recorded sha256; read only when
        # that database passed the hash pass (it is the very file of the plan), and only while it is still that file right before AND right after the read
        key_plan = service_remove.Plan()
        live = lay.xs / "state" / "crewhub.db"
        db_target = next((t for t in ready if t.path == live), None)
        if db_target is not None:
            rows = key_record(deps, live, db_target.want)
            if isinstance(rows, str):
                key_plan.stays.append(f"the keys the service made: {rows}, so none of them is removed")
            else:
                try:
                    service_remove.service_key_items(fs, rows, lay.xc / "secrets", iid, key_plan, set(confirmed))
                except (OSError, service_fs.UnsafePath):
                    key_plan.stays.append("the keys the service made: they could not be looked at, so none of them is removed")
        elif any(e.path == live for e in plan.files):
            key_plan.stays.append(f"the keys the service made: {live} is not the database of the plan any more, so its record is not read and none of them is removed")
        keys = [Target("service key", item.path, item.want, item.digest) for item in key_plan.items if item.label == "service key"]
        ready = [t for t in ready if t.group == "database"] + keys + [t for t in ready if t.group != "database"]
        # -- the deletes, then the folders deepest first (each only when empty)
        deleting = Progress(deps, "deleting", len(ready), sum(t.want.size for t in ready))
        folders = [Target("folder", f, plan.folder_stats[f]) for f in plan.folders if f in plan.folder_stats]
        planned = confirmed | {t.path for t in keys} | set(plan.folders) | set(plan.roots)
        marked = db_target is not None and service_remove.leave_mark(fs, lay)
        for target in [*ready, *folders]:
            if target.group != "folder":
                deleting.before(target)
            if target.group in LOOKED_AGAIN and not _still_planned(fs, target, uid):  # look 2 (outside review round 2): right before its delete, no remove_if otherwise
                deleting.after(target)
                left.append(f"{target.path} (it changed after it was hashed: touched or written again)")
                continue
            try:
                result = fs.remove_if(target.path, target.want, target.digest, None, True)
            except (OSError, service_fs.UnsafePath):
                result = "changed"
            if result not in REMOVE_WORDS:
                stopped_early = f"the delete stopped at {target.path}: an answer it does not know ({ascii(result)[:40]})"
                break
            if target.group != "folder":
                deleting.after(target)
            if result == "deleted":
                deleted.setdefault(target.group, []).append(target)
            elif result == "missing":
                gone.append(target.path)
            elif result == "changed":
                left.append(f"{target.path} (it changed since the plan, or has more than one hard link)")
            else:  # not empty
                try:
                    extra = sorted(n for n in fs.names(target.path) if target.path / n not in planned)
                except (OSError, service_fs.UnsafePath):
                    extra = []
                if extra:
                    left += [f"{target.path / n} (not in the plan: it appeared or was never listed)" for n in extra[:SHOWN]]
                    if len(extra) > SHOWN:
                        left.append(f"{target.path}: {len(extra) - SHOWN} more entries not in the plan")
        else:
            deleting.say()
        if marked:
            service_remove.drop_mark(fs, lay)
    finally:
        lock.close()  # held to the last delete
    waits = deps.ran_before(lay, lay.xd / "current")  # what a start asks: an older copy of a database in the state folder stops it
    report(deps, lay, plan, deleted, left, gone, key_plan, keys, stopped_early, waits)
    return cmd.EXIT_RED if (left or stopped_early or plan.stays or key_plan.stays or waits) else cmd.EXIT_OK


def older_copies(fs, state: Path) -> list[Path]:  # noqa: ANN001
    """The folders in the state folder that hold a copy of a database: `before-anew-...`, `crewhub-rescued-...`."""
    found = []
    try:
        names = fs.names(state)
    except (OSError, service_fs.UnsafePath):
        return []
    for name in names:
        try:
            st = fs.lstat(state / name)
            if st is not None and st.kind == "dir" and any(".db" in inside for inside in fs.names(state / name)):
                found.append(state / name)
        except (OSError, service_fs.UnsafePath):
            pass
    return found


def report(deps, lay, plan: Plan, deleted: dict, left: list[str], gone: list[Path], key_plan, keys: list, stopped_early: str, waits: str | None) -> None:  # noqa: ANN001
    out, fs = deps.out, deps.fs
    removed = [t for group in deleted.values() for t in group if t.group != "folder"]
    count, size = len(removed), sum(t.want.size for t in removed)
    partly = bool(left or stopped_early or plan.stays or key_plan.stays or waits)  # anything left and named, a planned file or a key, makes the run partial
    out(f"crewhub data is {'only PARTLY removed' if partly else 'removed'}: {files(count)} ({human(size)}) deleted.")
    if stopped_early:
        out(f"STOPPED: {stopped_early}; what came after it was not looked at.")
    out("removed:")
    shown = {"database": "database", "service key": "the keys the service made for this install", "adopt.log": "adopt.log", "uploads": "uploads", "backups": "backups"}
    for group in DELETE_ORDER:
        done = deleted.get(group, [])
        if done:
            out(f"  {shown[group]}: {files(len(done))} ({human(sum(t.want.size for t in done))})")
    if deleted.get("folder"):
        out(f"  and {len(deleted['folder'])} empty folders under {lay.xs / 'uploads'} and {lay.xs / 'backup'}")
    for path in gone:
        out(f"gone before the delete: {path}")
    for line in [*left, *plan.stays, *key_plan.stays]:
        out(f"left in place: {line}")
    planned = {e.path for e in plan.files} | {t.path for t in keys}
    if any(t.path == lay.xs / "state" / "crewhub.db" for t in deleted.get("database", [])):
        line = service_remove.keys_left_line(fs, lay.xc / "secrets", planned)
        if line:
            out(line)
    remaining = []
    for path in sorted(planned):
        try:
            if fs.lstat(path) is not None:
                remaining.append(str(path))
        except (OSError, service_fs.UnsafePath):
            remaining.append(str(path))
    if remaining:
        out(service_remove.NOT_GONE)
        for path in remaining[:SHOWN]:
            out(f"  {path}")
        if len(remaining) > SHOWN:
            out(f"  ... and {len(remaining) - SHOWN} more")
    if deleted.get("service key"):
        out("The keys the service made for this install were removed (their record was in the database): crewhub service start makes new ones.")
    older = older_copies(fs, lay.xs / "state") if waits else []
    for folder in older:
        out(f"An older copy of a database is still in {folder}. crewhub does not start beside it. Remove that folder yourself, or run crewhub service begin-anew.")
    if waits and not older:
        out(f"crewhub does not start now: {waits}")
    out(
        "The service is stopped."
        if waits
        else "The service is stopped. crewhub service start runs it again with an empty database: you set up the owner account again, as on a fresh install."
        " A reboot before that starts it too, with an empty database."
    )
    out("crewhub service uninstall --purge-data removes the install too.")


def cmd_purge_my_data(cmd, deps, args: argparse.Namespace) -> int:  # noqa: ANN001
    refused = cmd.Refused
    if not (deps.platform.startswith("linux") or deps.platform == "darwin"):
        raise refused("the service commands are for Linux (and WSL with systemd) and macOS in this release")
    if deps.uid() == 0:
        raise refused("purge-my-data is for the person at a terminal, as the install's own user: never as root")
    lay = cmd.layout(deps)
    try:
        manifest, _inv, _ = service_remove.load(cmd, deps, lay)  # the install id is the one the delete asks for: no identity, no list
        busy = in_flight(deps.fs, lay)
        if busy is not None:
            raise refused(busy)
        plan = build_plan(deps.fs, lay, deps.uid())
    except (service_remove.PlanRefused, PlanRefused) as exc:
        raise refused(str(exc)) from None
    except service_fs.UnsafePath as exc:
        raise refused(f"a symbolic link stands in the way ({exc}): nothing was listed, nothing was removed") from None
    print_plan(deps, lay, plan, manifest["install_id"], bool(args.all))
    if not deps.isatty():
        deps.out(
            "DRY RUN: nothing was deleted. To delete, run the same command at a terminal: it asks for the full install id, then for "
            f"{CONFIRM_WORD}, stops the service and deletes exactly this list."
        )
        return cmd.EXIT_OK
    return run_delete(cmd, deps, lay, manifest, plan)
