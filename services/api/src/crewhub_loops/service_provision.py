"""CL-536 slice 6 (design note §6b step 0): the keys of a service install are made by THE API,
inside its own process.

The desktop app has a helper program (`provision`) that opens the database itself. A service
must not: the API holds the DB-owner lock and is the ONLY writer of the database. A browser
session supplies no CLI identity and the unix socket grants no enrolment privilege, so
neither is used. Instead the API runs this task:

- it makes, in `XC/secrets` (0700, files 0400, created exclusively and renamed in without
  replacing, the digest taken from the written inode, never printed): the machine's HOST key
  (+ its local enrolment and `host.id`), the agents' keys (`builder`, `postman`,
  `team-probe`), the lane watch's key (CL-776: in a slot of its own, see `LANE_WATCH_AGENT`),
  and, once the owner has an account AND the crewhub lead exists, the lead's agent key and its
  ADMIN key;
- it TICKS every 5 seconds from the API's start, until the owner has an account, the lead is
  named and every key exists; the first tick runs at the start, and a tick that finds every
  key present does nothing (so a restart of a finished install costs one look and the task
  ends);
- a key file that is there, fit (a regular file of ours, mode 0400) and known to the API is
  KEPT: never replaced, never read. A key file without a registration, or a note that a run
  was interrupted, is `attention`: it is reported (fixed words, in the log) and a person
  looks; the key is never deleted then.

The task does the file work through a `Keystore` (a folder of key files:
`service_keys.DirKeystore` for real, a fake in the tests), and the registrations through the
API's own `AgentKeys` and `HostKeys` on the API's own database. Output is FIXED WORDS and
file names, never a key or a digest.
"""

import asyncio
import hashlib
import logging
import os
import re
import secrets
import socket
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from crewhub_loops.auth.agents import AgentKeyError, AgentKeys
from crewhub_loops.auth.hosts import HostKeyError, HostKeys
from crewhub_loops.db.connection import Database
from crewhub_loops.timeutil import now_iso

log = logging.getLogger(__name__)

TICK_SECONDS = 5.0
AGENT_KEYS = (
    "builder",
    "postman",
    "team-probe",
)  # the agents the generic profile seeds with a key slot besides the lead

# CL-776: the lane watch of a service install (`scripts/lane-watch`, agent `lane-watch`, role
# `probe`). The generic profile is read only on a fresh database, so an install made before has no
# such agent: this task makes the ROW and then the KEY, and only for a row it made itself: when no
# principal of that name exists it makes one (`agent_admin.create_agent_rows`, as `system`; the
# audit entry `agents.create` by `system` is what says "made here" in a later round). A principal
# of that name it did not make (production's hand-made row, an earlier one, a person) is LEFT: no
# row, no key, nothing changed, the word `left` (logged once by `log_tick`). Its key is NOT one of
# the jobs' keys (`_jobs_keys`), and every step of it runs inside one guard in `tick`: nothing
# about the lane watch can stop the round or hold the host watch or the postman back.
LANE_WATCH_AGENT = "lane-watch"
LANE_WATCH_SESSION = "default"  # a placeholder for the NOT NULL column: the watch is no herdr lane
LANE_WATCH_DISPLAY = "Lane watch"


class Keystore(Protocol):
    def key_state(self, filename: str) -> str: ...
    def exists(self, filename: str) -> bool: ...
    def pending_exists(self, scope: str, name: str) -> bool: ...
    def pending_start(self, scope: str, name: str) -> None: ...
    def pending_done(self, scope: str, name: str) -> None: ...
    def make_key(self, scope: str, name: str) -> tuple[str, int]: ...
    def remove_if_inode(self, filename: str, inode: int) -> str: ...
    def write_private(self, filename: str, text: str) -> None: ...
    def host_id(self) -> str | None: ...


class _RegisteredError(Exception):
    """The registry holds the key now, but a later step failed: the key and its note stay and a
    person looks (the key is never deleted then)."""


@dataclass
class Tick:
    words: dict[str, str] = field(
        default_factory=dict
    )  # file name -> kept | made | waiting | attention | left (CL-776: the lane watch only)

    @property
    def waiting(self) -> bool:
        return "waiting" in self.words.values()

    @property
    def attention(self) -> bool:
        return "attention" in self.words.values()

    @property
    def complete(self) -> bool:
        return not self.waiting and not self.attention and bool(self.words)

    @property
    def idle(self) -> bool:
        """Nothing was made and nothing is waiting: every key was already there."""
        return self.complete and all(word == "kept" for word in self.words.values())


READY_FILE = "keys-ready"  # in XS/run: the three jobs' units wait for it (crewhub-wait-ready)


# CL-762: in XS/run, the FILE NAMES of the jobs' keys on `attention`, read by service status
ATTENTION_FILE = "keys-attention"


def _jobs_keys(label: str) -> list[str]:
    """The key files the jobs need: the machine's host key and the agents' keys."""
    return [f"host-{label}.key", *(f"agent-{name}.key" for name in AGENT_KEYS)]


def jobs_ready(result: Tick, label: str) -> bool:
    """The jobs can start: the machine's host key and the agents' keys exist and are known to
    this API (made now or kept). The lead's keys wait for the owner; the jobs do not need them."""
    return all(result.words.get(name) in ("made", "kept") for name in _jobs_keys(label))


def jobs_attention(result: Tick, label: str) -> list[str]:
    """CL-762: the FILE NAMES of the jobs' keys whose word is `attention` (a key file this API's
    database does not know, e.g. one left by an earlier install whose database a purge removed).
    Names only: never a key, a digest or a path."""
    return [name for name in _jobs_keys(label) if result.words.get(name) == "attention"]


# CL-843: in XS/run, beside `keys-ready`: the lane watcher's key is KNOWN to this API (its word
# is `made` or `kept`). The macOS launcher starts lane-watch only when this file and `keys-ready`
# hold the same run id.
LANE_READY_FILE = "lane-ready"


def _put_marker(folder: Path, name: str, text: str) -> None:
    """A small non-secret file, 0600, put in place by one rename. The temporary file is created
    EXCLUSIVELY with a random part in its name (as `write_attention`): anything at that name is an
    `OSError`, never someone else's file."""
    temp = folder / f".{name}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            data = text.encode()
            while data:  # every byte, or a failure: a short write is never renamed into place
                done = os.write(fd, data)
                if done <= 0:
                    raise OSError(f"{name}: the write made no progress")
                data = data[done:]
        finally:
            os.close(fd)
        os.replace(temp, folder / name)
    except OSError:
        try:
            os.unlink(temp)  # our own leftover, by its literal name
        except OSError:
            pass
        raise


def write_ready(folder: Path, run_id: str = "") -> None:
    """The file the job units wait for, 0600, put in place by one rename. CL-843: it holds this API
    run's id (not a secret; the Linux units only look for the file), which `lane-ready` repeats."""
    _put_marker(folder, READY_FILE, run_id)


def lane_ready(result: Tick) -> bool:
    """CL-843: the lane watcher may start: its key is known to this API (made now or kept).
    `attention`, `left` (a principal of that name this task did not make) or no word never are."""
    return result.words.get(f"agent-{LANE_WATCH_AGENT}.key") in ("made", "kept")


def clear_lane_ready(folder: Path) -> None:
    try:
        os.unlink(folder / LANE_READY_FILE)
    except FileNotFoundError:
        pass


def clear_lane_ready_at_start(folder: Path) -> None:
    """At the start of the API. A file of an earlier run holds that run's id, so it never admits the
    lane watcher even when it cannot be removed: a failure is logged and the start goes on."""
    try:
        clear_lane_ready(folder)
    except OSError as exc:
        log.warning("provision: an old lane-ready could not be removed (%s)", type(exc).__name__)


class LaneReadiness:
    """CL-843: keeps `run/lane-ready` in step with the lane watcher's word, apart from the jobs'
    readiness: a failure here is logged (once per change) and tried again at the next `update`, and
    never stops the round."""

    def __init__(self, folder: Path, run_id: str) -> None:
        self.folder = folder
        self.run_id = run_id
        self.published = False
        self._failed: str | None = None

    def update(self, result: Tick) -> bool:
        """Make the file say `result`. True when it does."""
        want = lane_ready(result)
        try:
            if want and not self.published:
                _put_marker(self.folder, LANE_READY_FILE, self.run_id)
            elif not want and self.published:
                clear_lane_ready(self.folder)
        except OSError as exc:
            failure = type(exc).__name__
            if failure != self._failed:
                log.warning(
                    "provision: the lane watcher's readiness could not be %s (%s)",
                    "written" if want else "removed",
                    failure,
                )
            self._failed = failure
            return False
        self.published = want
        self._failed = None
        return True


def clear_ready(folder: Path) -> None:
    """At the start of the API: a file of an earlier run says nothing about this one."""
    try:
        os.unlink(folder / READY_FILE)
    except FileNotFoundError:
        pass


def write_attention(folder: Path, names: list[str]) -> None:
    """CL-762: `keys-attention` holds the file names, one per line, 0600, put in place by one
    rename. The temporary file is created EXCLUSIVELY (as `auth/owner.py` writes `owner-state`):
    anything already at its name is an `OSError`, never a wait and never someone else's file. Its
    name carries a random part, so a file left by a killed process whose pid is used again later
    never blocks a write."""
    temp = folder / f".{ATTENTION_FILE}.{os.getpid()}.{secrets.token_hex(8)}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            data = "".join(f"{name}\n" for name in names).encode()
            while data:  # every byte, or a failure: a short write is never renamed into place
                done = os.write(fd, data)
                if done <= 0:
                    raise OSError("keys-attention: the write made no progress")
                data = data[done:]
        finally:
            os.close(fd)
        os.replace(temp, folder / ATTENTION_FILE)
    except OSError:
        try:
            os.unlink(temp)  # our own leftover, by its literal name
        except OSError:
            pass
        raise


def clear_attention(folder: Path) -> None:
    """At the start of the API, and as soon as no job key is on `attention`."""
    try:
        os.unlink(folder / ATTENTION_FILE)
    except FileNotFoundError:
        pass


def clear_attention_at_start(folder: Path) -> None:
    """At the start of the API: the file is a notice, so a failure to remove an old one (a run
    folder without write permission, a folder of that name) is logged and the start goes on."""
    try:
        clear_attention(folder)
    except OSError as exc:
        log.warning(
            "provision: an old keys-attention could not be removed (%s)", type(exc).__name__
        )


def say_attention(folder: Path, names: list[str], said: list[str] | None) -> list[str] | None:
    """After each round: the file says exactly `names`, or is gone when there are none. `said` is
    what the last call left in place (None: no file); only a change touches the folder. Never
    raises (a start goes on): on an OSError the file is removed, best effort, and the next round
    tries again. Returns what the file says now."""
    if names == (said or []):
        return said
    try:
        if names:
            write_attention(folder, names)
            return list(names)
        clear_attention(folder)
        return None
    except OSError as exc:
        log.warning(
            "provision: the keys-attention file could not be updated (%s)", type(exc).__name__
        )
        try:
            clear_attention(folder)
        except OSError:
            return said  # it could not be removed either: the next round tries again
        return None


def record_made(db: Database, filename: str, digest: str, install_id: str) -> bool:
    """CL-762: the service of the install `install_id` made `filename` in its key folder with these
    bytes (`digest`, the sha256 of exactly what it wrote): one row of `service_key_files`, replaced
    when the same name is made again. The purge removes a file only through this record, only for
    its OWN install id, and only while the file is still exactly the recorded one. It is written
    right after the file is made and BEFORE the key is registered (outside review round 1 on
    #1669), so no registered key of this service is ever unrecorded. False when the row could not
    be written: the caller then keeps the run's note (the key never counts as made). Never
    raises."""
    try:
        with db.write() as conn:
            conn.execute(
                "INSERT INTO service_key_files (file_name, sha256, install_id, made_at)"
                " VALUES (?, ?, ?, ?) ON CONFLICT (file_name) DO UPDATE SET"
                " sha256 = excluded.sha256, install_id = excluded.install_id,"
                " made_at = excluded.made_at",
                (filename, digest, install_id, now_iso()),
            )
    except sqlite3.Error as exc:
        log.warning("provision: %s could not be recorded (%s)", filename, type(exc).__name__)
        return False
    return True


def host_label() -> str:
    label = re.sub(r"[^a-z0-9]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")[:40]
    return label or "host"


def tick(db: Database, store: Keystore, label: str, install_id: str = "") -> Tick:
    """One round (see the module docstring). Never raises for a registry or file problem: the word
    says it. CL-762: with the service's `install_id` (its manifest's, `settings.install_id`) every
    file this round makes is recorded for the purge; without one (no service install) nothing is.

    What cannot be one atomic step: the key FILE is made on the disk before its row is written. A
    crash between the two leaves an unrecorded key with the run's note: the next round says
    `attention` (a person looks) and a purge leaves that file and names it. The row comes before the
    registration, so a crash after it leaves a recorded key nobody registered: `attention` again,
    and the purge removes it (the service did make it). `host.id` is written after the host's
    enrolment (it holds the new host id) and recorded right after it; a crash between leaves the
    note, so `attention`."""
    result = Tick()
    registry = AgentKeys(db)
    hosts = HostKeys(db)

    def live(name: str, scope: str) -> bool:
        return any(
            agent.id == name
            and any(key.revoked_at is None and key.scope == scope for key in agent.keys)
            for agent in registry.list_agents(with_keys=True)
        )

    def slot(
        scope: str,
        name: str,
        register: Callable[[str], object],
        known: Callable[[], bool] | None = None,
        waiting: tuple[type[Exception], ...] = (),
    ) -> str:
        filename = f"{scope}-{name}.key"
        state = store.key_state(filename)
        if store.pending_exists(scope, name):
            if state == "absent":
                store.pending_done(
                    scope, name
                )  # an interrupted run left a note but no key: nothing to resolve
            else:
                # a key without a known registration: a person looks (we never read it)
                return "attention"
        if state == "bad":
            return "attention"
        if state == "ok":
            return "kept" if known is None or known() else "attention"
        store.pending_start(scope, name)
        try:
            digest, inode = store.make_key(scope, name)
        except FileExistsError:
            store.pending_done(
                scope, name
            )  # somebody else made the file meanwhile: the note never covered a key of ours
            return "attention"
        except OSError:
            if store.key_state(filename) == "absent":
                store.pending_done(scope, name)
            return "attention"
        except Exception:  # noqa: BLE001 - a fixed-sentence KeyFileError and the like
            if store.key_state(filename) == "absent":
                store.pending_done(scope, name)
            return "attention"
        if install_id and not record_made(db, filename, digest, install_id):
            # CL-762: not recorded, so not made: the key nobody registered goes again (by its inode)
            # and the run's note STAYS; the next round clears it and makes the key again
            store.remove_if_inode(filename, inode)
            return "attention"
        try:
            register(digest)
        except _RegisteredError:
            return "attention"
        except waiting:
            return _removed(store, filename, inode, scope, name, "waiting")
        except (AgentKeyError, HostKeyError, sqlite3.Error, OSError):
            return _removed(store, filename, inode, scope, name, "attention")
        store.pending_done(scope, name)
        return "made"

    def agent_slot(name: str) -> str:
        return slot(
            "agent",
            name,
            lambda digest: registry.register_digest(name, digest, scope="agent"),
            lambda: live(name, "agent"),
        )

    for agent_name in AGENT_KEYS:
        result.words[f"agent-{agent_name}.key"] = agent_slot(agent_name)

    def enroll(digest: str) -> None:
        host_id, _fingerprint, _created = hosts.enroll(label, digest, local=True)
        text = f"{host_id}\nlabel={label}\n"
        try:
            store.write_private("host.id", text)
        except OSError:
            raise _RegisteredError from None  # the registry has the key now: the key must stay
        digest_of_id = hashlib.sha256(text.encode()).hexdigest()
        if install_id and not record_made(db, "host.id", digest_of_id, install_id):
            raise _RegisteredError  # CL-762: the note stays (`attention`), never "made" unrecorded

    def host_known() -> bool:
        """CL-725: the host key is known when `host.id` names a host THIS database has, with a key
        that is not revoked (the enrolment wrote that id). After a restore of another install's
        database the id is not there: `attention`, and the jobs wait (`jobs_ready`), where it
        said `kept` and the host watch was refused. No key file is read: only `host.id`."""
        host_id = store.host_id()
        return host_id is not None and (
            db.query_one(
                "SELECT 1 FROM hosts h WHERE h.id = ? AND EXISTS"
                " (SELECT 1 FROM host_keys k WHERE k.host_id = h.id AND k.revoked_at IS NULL)",
                (host_id,),
            )
            is not None
        )

    result.words[f"host-{label}.key"] = slot("host", label, enroll, host_known)

    # CL-776: the lane watch's row and key, after the jobs' keys, every step inside this one guard:
    # an error of any kind (a file, the database, a bug) is the word `attention`, said once per
    # change, and the round goes on, so the jobs' readiness is judged exactly as without it
    lane_watch_key = f"agent-{LANE_WATCH_AGENT}.key"
    try:
        owner = lane_watch_owner(db)
        if owner == "none":
            make_lane_watch_agent(db)
            owner = lane_watch_owner(db)
        result.words[lane_watch_key] = (
            agent_slot(LANE_WATCH_AGENT) if owner == "made here" else "left"
        )
        _say_lane_watch(None)
    except Exception as exc:  # noqa: BLE001 - see above: the lane watch never stops the round
        _say_lane_watch(type(exc).__name__)
        result.words[lane_watch_key] = "attention"

    lead = db.query_one(
        "SELECT principal_id FROM agents"
        " WHERE is_crewhub_lead = 1 AND disabled = 0 AND successor_id IS NULL",
        (),
    )
    if lead is None:
        result.words["the lead (not named yet)"] = "waiting"
    else:
        name = str(lead[0])
        result.words[f"agent-{name}.key"] = slot(
            "agent",
            name,
            lambda digest: registry.register_digest(name, digest, scope="agent"),
            lambda: live(name, "agent"),
        )
        result.words[f"admin-{name}.key"] = slot(
            "admin",
            name,
            lambda digest: registry.register_digest(name, digest, scope="admin"),
            lambda: live(name, "admin"),
            waiting=(AgentKeyError,),  # an admin key is allowed once the owner's account exists
        )
    return result


def lane_watch_owner(db: Database) -> str:
    """CL-776: "none" (no principal named `lane-watch`), "made here" (the agent this task made: the
    audit holds its `agents.create` by `system`, and it is still an enabled, internal `probe` that
    was not renamed) or "other" (any other principal of that name: never changed, no key made)."""
    if db.query_one("SELECT 1 FROM principals WHERE id = ?", (LANE_WATCH_AGENT,)) is None:
        return "none"
    made_here = db.query_one(
        "SELECT 1 FROM audit_entries WHERE action = 'agents.create' AND actor_id = 'system'"
        " AND target_id = ? LIMIT 1",
        (LANE_WATCH_AGENT,),
    )
    fit = db.query_one(
        "SELECT 1 FROM agents WHERE principal_id = ? AND role = 'probe'"
        " AND disabled = 0 AND successor_id IS NULL AND external = 0",
        (LANE_WATCH_AGENT,),
    )
    return "made here" if made_here is not None and fit is not None else "other"


def make_lane_watch_agent(db: Database) -> None:
    """CL-776: the row (principal + agent, audited as `system`), in one transaction that makes it
    only when no principal of that name exists at that moment. Raises on any failure (`tick`'s guard
    turns it into `attention`)."""
    from crewhub_loops.domain.agent_admin import create_agent_rows
    from crewhub_loops.domain.tx import write_tx

    with write_tx(db) as tx:
        if tx.query_one("SELECT 1 FROM principals WHERE id = ?", (LANE_WATCH_AGENT,)) is None:
            create_agent_rows(
                tx,
                actor_id="system",
                name=LANE_WATCH_AGENT,
                display_name=LANE_WATCH_DISPLAY,
                herdr_session=LANE_WATCH_SESSION,
                role="probe",
            )


_LANE_WATCH_SAID: list[str | None] = [None]  # the last failure the log named (None: none)


def _say_lane_watch(failure: str | None) -> None:
    """One warning per CHANGE of the lane watch's failure (a type name, never a value), not one per
    round: a failure that lasts is said once; a round without one forgets it."""
    if failure is not None and failure != _LANE_WATCH_SAID[0]:
        log.warning("provision: the lane watch's agent or key could not be made (%s)", failure)
    _LANE_WATCH_SAID[0] = failure


def _removed(store: Keystore, filename: str, inode: int, scope: str, name: str, word: str) -> str:
    """The registration did not happen: take the key we made away again. The note goes only when no
    key of ours remains."""
    if store.remove_if_inode(filename, inode) == "failed":
        return "attention"
    store.pending_done(scope, name)
    return word


def log_tick(result: Tick, previous: dict[str, str]) -> None:
    """A line only when a word CHANGED (fixed words and file names; never a key or a digest)."""
    for filename, word in result.words.items():
        if previous.get(filename) != word and word != "kept":
            log.info("provision: %s: %s", filename, word)
    previous.clear()
    previous.update(result.words)


async def run(
    db: Database,
    open_store: Callable[[], Keystore],
    label: str,
    *,
    interval: float = TICK_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_tick: Callable[[Tick], None] | None = None,
    install_id: str = "",
) -> Tick:
    """The API's task: tick until every key exists (or the task is cancelled with the API). The
    folder of key files is opened per round and let go again."""
    previous: dict[str, str] = {}
    while True:
        try:
            store = open_store()
        except Exception as exc:  # noqa: BLE001 - a secrets folder that is not fit is reported and tried again (a person fixes it)
            log.warning("provision: the secrets folder is not usable (%s)", type(exc).__name__)
            await sleep(interval)
            continue
        try:
            result = await asyncio.to_thread(tick, db, store, label, install_id)
        finally:
            close = getattr(store, "close", None)
            if close is not None:
                close()
        log_tick(result, previous)
        if on_tick is not None:
            on_tick(result)
        if result.complete:
            return result
        await sleep(interval)
