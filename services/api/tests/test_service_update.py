"""CL-536 slice 5: `crewhub service update` (a SIGNED tarball: verify, stop, backup, migrate through the candidate mode, flip ONE pointer, start), its recovery, and `crewhub
service restore` (only MOVES data aside).

EVERYTHING HERE IS IN MEMORY: the filesystem is `FakeFs`, which keeps what was WRITTEN apart from what is DURABLE and LOSES every entry that was not fsynced at a power cut;
the database is a few bytes of JSON (`FakeDb`); the lock, systemctl, minisign and the candidate migration are fakes; nothing touches the disk, a lock or a process.

THE POWER-CUT TEST is parametrised over the code's OWN step lists (`UPDATE_STEPS`, `RECOVERY_STEPS`), not a hand-picked set: the update is cut at every step boundary (and at the
pointer's rename in two ways: the disk kept the rename, or lost it), then, for every step the recovery takes, the recovery is cut too, and a last recovery runs. At every cut it proves
that the pointer is a valid release and that the backup snapshot survived on the post-cut disk; at the end the state is the old release with its snapshot restored, or the new release
finished forward, and the service has been started.
"""

import errno
import functools
import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import Mock

import pytest
import service_backup
import service_fs
import service_restore
import service_update

from fake_service_fs import FakeDb, FakeFs
from test_service_commands import (  # noqa: F401  (fake_tools is an autouse fixture)
    Recorder,
    fake_tools,
    service_cmd,
)

HOME = Path("/home/u")
XD, XC, XS, UNITS = (
    HOME / ".local/share/crewhub-loops",
    HOME / ".config/crewhub-loops",
    HOME / ".local/state/crewhub-loops",
    HOME / ".config/systemd/user",
)
OLD_RID, NEW_RID = "v1+" + "a" * 40, "v2+" + "b" * 40
IID = "0123456789abcdef0123"


@functools.cache
def pubkey() -> str:
    """The repository's own public key (CL-536: one source, no literal), read on first use (CL-836: a module that only imports a name from this file reads nothing)."""
    return (Path(__file__).resolve().parents[3] / "signing" / "minisign.pub").read_text().strip()


HELPER = (
    "HELPER='import sys\\n\\nMAX_MEMBERS, MAX_BYTES = 50_000, 600 * 1024 * 1024\\n"
    'REQUIRED = ("RELEASE", "WEB-BUILT", "install.sh", "services/api/src/crewhub_loops/db/migrations/004_m.sql")\\n'
    'ALLOWED_ROOTS = ("RELEASE", "WEB-BUILT", "install.sh", "services", "signing", "clients", "infra")\\n\\n'
    "'\\n"
)
INSTALL_SH = HELPER.replace("\\n", "\n")


SAME_IN_EVERY_RELEASE = (
    "service_backup.py",
    "crewhub-backup.timer",
)  # support files that did not change between v1 and v2


def bin_text(version: str, src: str) -> bytes:
    return f"# {src} {'same' if src in SAME_IN_EVERY_RELEASE else version}\n".encode()


def unit_template(version: str, name: str) -> bytes:
    tag = "same" if name in SAME_IN_EVERY_RELEASE else version
    return f"{service_cmd.UNIT_MARK} {name} {tag} @XD@ @PORT@\n[Service]\nExecStart=@XD@/bin/crewhub-launch\n".encode()


def unit_text(version: str, name: str) -> bytes:
    """What the install writes for that template: this install's paths put in."""
    return (
        unit_template(version, name).replace(b"@XD@", str(XD).encode()).replace(b"@PORT@", b"8420")
    )


def support_members(version: str) -> dict[str, bytes]:
    """The `clients/` files and the unit templates a release carries."""
    return {
        **{f"clients/{src}": bin_text(version, src) for src, _dest, _mode in service_cmd.BIN_FILES},
        **{f"infra/service/{name}": unit_template(version, name) for name in service_cmd.UNITS},
    }


class PowerCut(BaseException):
    """The machine lost power here. Not an Exception, so nothing under test can swallow it."""


def tarball(
    extra: dict[str, bytes] | None = None,
    drop: tuple[str, ...] = (),
    links: dict[str, str] | None = None,
) -> bytes:
    files = {
        "RELEASE": b"version=v2\ncommit=" + b"b" * 40 + b"\n", "WEB-BUILT": b"built-web=apps/web/dist\n", "install.sh": INSTALL_SH.encode(),
        **{f"services/api/src/crewhub_loops/db/migrations/{n:03d}_m.sql": b"SELECT 1;" for n in range(1, 5)},
        **support_members("v2"),
    }  # fmt: skip
    files.update(extra or {})
    for name in drop:
        files.pop(name, None)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return buf.getvalue()


GOOD = tarball()


class UnitRecorder(Recorder):
    """`Deps.run` for a world: `systemctl --user start/stop` changes the fake's state (RUNNING or not), so a test asks what runs, not how often start was called."""

    def __init__(self, world: "World") -> None:
        super().__init__()
        self.world = world

    def __call__(self, argv: list[str], **kw: object):  # noqa: ANN204
        done = super().__call__(argv, **kw)
        if argv[0].endswith("systemctl") and argv[2:3] == ["start"]:
            if self.world.start_fails:
                return subprocess.CompletedProcess(argv, 1, "", "Job failed")
            self.world.active = True
        elif argv[0].endswith("systemctl") and argv[2:3] == ["stop"]:
            self.world.active = False
        return done


WRAPPER = HOME / ".local/bin/crewhub"


def wrapper_text(version: str) -> bytes:
    """The `crewhub` command: before this change it only ran the CLI (v1); the update gives it the socket (CL-536)."""
    if version == "v1":
        return f'#!/bin/sh\n# crewhub-service wrapper (CL-536)\nexec "{XD}/current/.venv/bin/python" "{XD}/current/clients/crewhub.py" "$@"\n'.encode()
    return service_cmd.wrapper_body(XD, XS, XC).encode()


# CL-836: the power-cut matrix (`power_cut_cases`) is built at collection, when every importer of this module collects it. It only lists which recovery steps an update cut
# leads to; the update reads the manifest's key only for its form (`service_extract.PUBKEY_RE`) and hands it to the fake `minisign`, which answers by rule, so the steps
# never depend on the key's bytes. The probe uses this key of the right form, and collection reads no file; every test's World still carries the repository's own key.
STEP_PROBE_KEY = "A" * 56


class World:
    def __init__(self, tar_bytes: bytes = GOOD, *, key: str | None = None) -> None:
        self.fs = FakeFs()
        self.db = FakeDb(self.fs)
        self.active = True  # the service runs from the start
        self.start_fails = False
        self.snapshots = 0
        self.run = UnitRecorder(self)
        self.run.when("show-user", "x", out="yes\n")
        self.held: set[int] = set()
        self.next_lock = 100
        self.cut: str | None = None
        self.clock = [0.0]
        self.seen: list[str] = []
        self.dl = Path("/dl")
        fs = self.fs
        for n in range(1, 4):
            fs.put(
                XD / "releases/v1/services/api/src/crewhub_loops/db/migrations" / f"{n:03d}_m.sql",
                "SELECT 1;",
            )
        fs.put(XD / "releases/v1/RELEASE", "version=v1\ncommit=" + "a" * 40 + "\n")
        fs.link(XD / "current", "releases/v1")
        for src, dest, _mode in service_cmd.BIN_FILES:
            fs.put(XD / "bin" / dest, bin_text("v1", src))
        for unit in service_cmd.UNITS:
            fs.put(UNITS / unit, unit_text("v1", unit))
        fs.put(WRAPPER, wrapper_text("v1"))
        fs.put(
            XC / "install-inventory.json",
            json.dumps(
                {"v": 1, "install_id": IID, "dirs": [], "files": [], "releases": {"v1": "0" * 64}}
            ),
        )
        manifest = {
            "v": 1,
            "install_id": IID,
            "port": 8420,
            "release": OLD_RID,
            "pubkey": pubkey() if key is None else key,
            "uploads_backup": False,
        }
        fs.put(XC / "service.json", json.dumps(manifest))
        fs.put(XS / "state/crewhub.db", json.dumps({"v": 3, "rows": ["old"], "audit": []}))
        fs.put(XS / "state/.owner-lock-v1", "1\n")
        fs.put(XS / "uploads/a.txt", "hello")
        fs.mkdirs(XS / "backup")
        fs.put(self.dl / "crewhub-loops-v2.tar.gz", tar_bytes)
        fs.put(
            self.dl / "SHA256SUMS",
            f"{hashlib.sha256(tar_bytes).hexdigest()}  crewhub-loops-v2.tar.gz\n",
        )
        fs.put(self.dl / "SHA256SUMS.minisig", "sig")
        fs.sync_all()

    # ---- the seams
    def checkpoint(self, name: str) -> None:
        self.seen.append(name)
        if name == self.cut:
            raise PowerCut(name)

    def take_lock(self, _state: Path, _iid: str, _rid: str) -> int:
        if self.held:
            raise service_cmd.Refused("another owner holds the database")
        self.next_lock += 1
        self.held.add(self.next_lock)
        return self.next_lock

    def release_lock(self, lock: int) -> None:
        self.held.discard(lock)

    def candidate(self, _launcher: Path, _rid: str, lock: int, _held: int | None) -> int:
        assert lock in self.held
        self.fs.unlink(
            XS / "update/candidate-token"
        )  # the launcher's candidate mode consumes the one-shot token
        data = json.loads(self.fs.read_bytes(XS / "state/crewhub.db"))
        data["v"], data["rows"] = 4, data["rows"] + ["migrated"]
        self.fs.db_write(XS / "state/crewhub.db", json.dumps(data).encode())
        return 0

    def snapshot(self, lay, version: str, commit: str, install_id: str):  # noqa: ANN001, ANN201
        """The archive (the real format) and a proof, written WITHOUT any fsync: it is the update that must make them durable."""
        db_bytes = self.fs.read_bytes(XS / "state/crewhub.db")
        schema = json.loads(db_bytes)["v"]
        uploads = io.BytesIO()
        with tarfile.open(fileobj=uploads, mode="w") as tar:
            for name in self.fs.listdir(XS / "uploads"):
                data = self.fs.read_bytes(XS / "uploads" / name)
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        meta = {
            "schema": 1,
            "user_version": schema,
            "parts": {
                "crewhub.db": {
                    "sha256": hashlib.sha256(db_bytes).hexdigest(),
                    "size": len(db_bytes),
                },
                "uploads.tar": {
                    "sha256": hashlib.sha256(uploads.getvalue()).hexdigest(),
                    "size": len(uploads.getvalue()),
                },
            },
        }
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as tar:
            for name, data in (
                ("crewhub.db", db_bytes),
                ("uploads.tar", uploads.getvalue()),
                ("BACKUP.json", json.dumps(meta).encode()),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        self.snapshots += 1  # a name nobody had, as the real one's time makes it
        name = f"crewhub-backup-{version}-20261026T0000{self.snapshots:02d}Z.tar"
        proof = f".gate-{self.snapshots:016x}"
        self.fs.write_new(XS / "backup" / name, out.getvalue())
        self.fs.write_new(XS / "backup" / proof, b'{"v": 1}')
        return name, schema, proof

    def build(self, release: Path, _uv: str, _held: int | None) -> None:
        """What `service_release` leaves in a release: the venv (a file, a link), its proof, the tree hash: written like the real thing does, NOT fsynced (the update must)."""
        fs = self.fs
        fs.mkdirs(release / ".venv/bin")
        fs.mkdirs(release / ".venv/lib")
        fs.write_new(release / ".venv/bin/python", b"#!python")
        fs.write_new(release / ".venv/lib/site.py", b"x = 1")
        fs.symlink(release / ".venv/bin/python3", "python")
        fs.write_new(release / ".venv-ok", b"ok")
        fs.write_new(release / ".tree-sha256", b"0" * 64)

    def tree_hash(self, release: Path) -> str:
        files = {
            k: v
            for k, v in self.fs.tree_files(release).items()
            if k.split("/")[0] not in (".venv", ".venv-ok", ".tree-sha256")
        }
        return hashlib.sha256(
            json.dumps(sorted((k, v.decode("latin1")) for k, v in files.items())).encode()
        ).hexdigest()

    def unit_state(self, _unit: str, *, deadline: float | None = None) -> str:
        return "active" if self.active else "inactive"

    def health(self, _port: int) -> dict:
        target = self.fs.readlink(XD / "current") or ""
        rid = NEW_RID if target.endswith("v2") else OLD_RID
        return {"ok": True, "installId": IID, "releaseId": rid}

    def sleep(self, seconds: float) -> None:
        self.clock[0] += (
            seconds  # the fake clock the 30 s and 60 s deadlines read (no real waiting)
        )

    def deps(self, **over: object):  # noqa: ANN201
        base = {
            "home": HOME, "run": self.run, "which": lambda name: "/fake/uv" if name == "uv" else None, "fs": self.fs, "db": self.db, "checkpoint": self.checkpoint,
            "take_lock": self.take_lock, "release_lock": self.release_lock, "run_candidate": self.candidate, "snapshot": self.snapshot, "build": self.build,
            "tree_hash": self.tree_hash, "ports_open": lambda _p: [], "minisign": lambda: "/usr/bin/minisign", "unit_state": self.unit_state, "health": self.health,
            "ports_ok": lambda *_a, **_k: [], "uid": lambda: 1000, "user": lambda: "x", "platform": "linux", "out": lambda _t: None, "sleep": self.sleep, "monotonic": lambda: self.clock[0],
            "now": lambda: 1_700_000_000.0, "isatty": lambda: True, "typed": lambda _q: "restore", "is_wsl": False,
            "port_holder": lambda _p: "pid 4242 (a fake)",  # CL-638: never the real `ss`/`lsof` of the machine that runs the suite
        }  # fmt: skip
        base.update(over)
        return service_cmd.Deps(**base)

    def update(self, *args: str, **over: object) -> int:
        return service_cmd.main(["service", "update", *args], self.deps(**over))

    def update_new(self, **over: object) -> int:
        return self.update(str(self.dl / "crewhub-loops-v2.tar.gz"), **over)

    def power_cut(self, persist: tuple[Path, ...] = ()) -> None:
        self.fs.crash(persist)
        self.held.clear()
        self.cut = None

    # ---- facts about the disk
    def pointer(self) -> str:
        return (self.fs.readlink(XD / "current") or "").removeprefix("releases/")

    def manifest(self) -> dict:
        return json.loads(self.fs.read_bytes(XC / "service.json"))

    def database(self) -> dict:
        return json.loads(self.fs.read_bytes(XS / "state/crewhub.db"))

    def journal(self) -> list[dict]:
        return service_update.journal_all(self.deps(), service_cmd.Layout(HOME))

    def starts(self) -> int:
        return len([c for c in self.run.systemctl() if c[:1] == ["start"]])

    def built(self, tag: str) -> bool:
        """The release's environment and its proof are on the disk."""
        return all(
            self.fs.exists(XD / "releases" / tag / name)
            for name in (".venv/bin/python", ".venv/lib/site.py", ".venv-ok", ".tree-sha256")
        )


@pytest.fixture
def world() -> World:
    return World()


def test_the_happy_path_calls_exactly_the_update_steps_in_order(world: World) -> None:
    assert world.update_new() == 0
    assert world.seen == list(
        service_update.UPDATE_STEPS
    )  # the list the power-cut test is generated from is the list the code runs
    assert world.pointer() == "v2" and world.database() == {
        "v": 4,
        "rows": ["old", "migrated"],
        "audit": [],
    }
    manifest = world.manifest()
    assert (
        manifest["release"] == NEW_RID
        and manifest["previous"] == OLD_RID
        and "next" not in manifest
    )
    assert [e["phase"] for e in world.journal()] == [
        "staging",
        "begin",
        "stopped",
        "locked",
        "backed-up",
        "migrating",
        "migrated",
        "committed",
        "done",
    ]
    assert [c[0] for c in world.run.systemctl() if c[0] in ("stop", "start")] == ["stop", "start"]
    assert not world.fs.exists(XS / "update/IN-PROGRESS") and world.fs.exists(
        XD / "releases/v2/RELEASE"
    )
    assert not any(n.startswith("assets-") for n in world.fs.listdir(XS / "update"))


def test_only_a_command_that_is_byte_for_byte_this_installs_own_is_rewritten(
    world: World,
) -> None:
    this = f'exec "{XD}/current/.venv/bin/python" "{XD}/current/clients/crewhub.py" "$@"\n'
    other = wrapper_text("v1").replace(str(XD).encode(), b"/home/u/.local/share/other-install")
    cases = (other, other + this.encode(), b"#!/bin/sh\necho mine\n")
    for text in cases:
        w = World()
        w.fs.put(WRAPPER, text)
        said: list[str] = []
        assert w.update_new(out=said.append) == 0
        assert w.fs.read_bytes(WRAPPER) == text, "anything else is never rewritten"
        assert any("belongs to something else" in line for line in said)


def untouched(world: World) -> dict[str, bytes]:
    """Everything the old release lives on, apart from the update's own scratch folder."""
    files = {
        f"xs/{k}": v for k, v in world.fs.tree_files(XS).items() if not k.startswith("update/")
    }
    files |= {f"xd/{k}": v for k, v in world.fs.tree_files(XD).items()}
    return files | {f"xc/{k}": v for k, v in world.fs.tree_files(XC).items()}


@pytest.mark.parametrize(
    ("label", "build"),
    [
        ("an unexpected top-level member", lambda: tarball({"evil/x": b"x"})),
        ("a required member missing", lambda: tarball(drop=("WEB-BUILT",))),
        ("a link", lambda: tarball(links={"services/l": "/etc"})),
        ("an absolute name", lambda: tarball({"/etc/x": b"x"})),
        ("a dotdot name", lambda: tarball({"services/../x": b"x"})),
        (
            "RELEASE for another version",
            lambda: tarball({"RELEASE": b"version=v3\ncommit=" + b"c" * 40 + b"\n"}),
        ),
    ],
)
def test_a_bad_release_is_refused_and_nothing_changes(label: str, build) -> None:  # noqa: ANN001
    world = World(build())
    before = untouched(world)
    assert world.update_new() == 6, label
    assert world.pointer() == "v1" and not world.fs.exists(XD / "releases/v2")
    assert not [
        c for c in world.run.systemctl() if c[:1] in (["stop"], ["start"])
    ]  # the old release never stopped
    assert untouched(world) == before


def test_the_signature_the_digest_the_pinned_key_and_the_tag_are_checked() -> None:
    # minisign says no: the signature of SHA256SUMS does not verify with the key pinned at install
    world = World()
    world.run.rules.insert(0, (lambda argv: argv[:2] == ["/usr/bin/minisign", "-V"], (1, "")))
    before = untouched(world)
    assert world.update_new() == 6 and untouched(world) == before
    assert ["-P", pubkey()] == next(
        c for c in world.run.calls if c[:2] == ["/usr/bin/minisign", "-V"]
    )[-2:]  # the key is the one from the manifest
    # the tarball is not the one the signed list names
    bad = World()
    bad.fs.unlink(bad.dl / "SHA256SUMS")
    bad.fs.write_new(bad.dl / "SHA256SUMS", ("0" * 64 + "  crewhub-loops-v2.tar.gz\n").encode())
    assert bad.update_new() == 6 and not bad.fs.exists(XD / "releases/v2")
    # an install without a pinned key (an older one) cannot verify anything: refused
    nokey = World()
    manifest = nokey.manifest()
    del manifest["pubkey"]
    nokey.fs.unlink(XC / "service.json")
    nokey.fs.write_new(XC / "service.json", json.dumps(manifest).encode())
    assert nokey.update_new() == 6 and nokey.pointer() == "v1"
    # not newer
    assert World().update("/dl/crewhub-loops-v0.tar.gz") == 6
    # there is NO folder option, not even a hidden one
    with pytest.raises(SystemExit):
        service_cmd.build_parser().parse_args(["service", "update", "--release-dir", "x"])
    assert not any(
        "release-dir" in action.option_strings for action in service_cmd.build_parser()._actions
    )


# ================================================================================================================ the power-cut test
UPDATE_CUTS = [
    *service_update.UPDATE_STEPS,
    "renamed-before-fsync+kept",
    "inside-in-progress",
]  # generated from the code's own list; extra: the rename that the disk kept, and a cut while the mark is being written
RECOVERY_CUTS = [
    None,
    *service_update.RECOVERY_STEPS,
    "support-installed",
    "manifest-updated",
    "in-progress-removed",
    "units-started",
]  # the forward road shares the last four with the update
covered: set[str] = set()


def check_survival(world: World) -> None:
    """Right after a power cut, before any recovery: the pointer is a valid release, the data exists somewhere, and the backup snapshot survived."""
    fs = world.fs
    pointer = world.pointer()
    assert pointer in ("v1", "v2") and fs.exists(XD / "releases" / pointer / "RELEASE"), (
        "the pointer survived and names a whole release"
    )
    assert pointer == "v1" or world.built("v2"), (
        "a pointer that survived names a release whose environment and proof survived"
    )
    assert fs.exists(XS / "state/crewhub.db") or any(
        fs.exists(XS / "backup" / n / "crewhub.db")
        for n in fs.listdir(XS / "backup")
        if n.startswith("replaced-")
    ), "the data exists somewhere"
    entries = world.journal()
    backed = [e for e in entries if e.get("phase") == "backed-up" and e.get("archive")]
    for entry in (
        backed
    ):  # the snapshot the journal names is on the disk after the cut, whole, with its proof
        raw = fs.read_bytes(XS / "backup" / entry["archive"], 1 << 30)
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            assert {m.name for m in tar.getmembers()} == {
                "crewhub.db",
                "uploads.tar",
                "BACKUP.json",
            }
        assert fs.exists(XS / "backup" / entry["proof"])
    if any(e.get("phase") == "migrating" for e in entries):
        assert backed, "the migration was journaled, so the snapshot must have been durable"


def support_files(world: World) -> dict[str, bytes]:
    fs = world.fs
    return {
        **{
            f"bin/{dest}": fs.read_bytes(XD / "bin" / dest)
            for _src, dest, _mode in service_cmd.BIN_FILES
        },
        **{f"unit/{name}": fs.read_bytes(UNITS / name) for name in service_cmd.UNITS},
        "wrapper": fs.read_bytes(WRAPPER),
    }


def expected_support(version: str) -> dict[str, bytes]:
    return {
        **{f"bin/{dest}": bin_text(version, src) for src, dest, _mode in service_cmd.BIN_FILES},
        **{f"unit/{name}": unit_text(version, name) for name in service_cmd.UNITS},
        "wrapper": wrapper_text(version),
    }


def mid_support(world: World) -> bool:
    """After a cut: every support file is whole, of the old or of the new release (never half written)."""
    got, old, new = support_files(world), expected_support("v1"), expected_support("v2")
    return all(value in (old[key], new[key]) for key, value in got.items())


def end_state(world: World, durable_pointer: str, update_cut: str) -> None:
    fs = world.fs
    tag = world.pointer()
    assert tag == durable_pointer, "recovery never moves the pointer"
    manifest = world.manifest()
    assert manifest["release"] == (NEW_RID if tag == "v2" else OLD_RID) and "next" not in manifest
    assert not fs.exists(XS / "update/IN-PROGRESS")
    replaced = [n for n in fs.listdir(XS / "backup") if n.startswith("replaced-")]
    if tag == "v2":  # the new release, finished forward: migrated, NEVER restored over
        assert (
            world.database() == {"v": 4, "rows": ["old", "migrated"], "audit": []} and not replaced
        )
        assert world.journal()[-1]["phase"] == "done"
    else:  # the old release with its data as the snapshot had it
        assert world.database() == {"v": 3, "rows": ["old"], "audit": []}
        holders = [
            n for n in replaced if fs.exists(XS / "backup" / n / "crewhub.db")
        ]  # a folder of a run that was cut early may hold only its note
        for name in holders:  # what a restore replaced was kept, whole
            assert json.loads(fs.read_bytes(XS / "backup" / name / "crewhub.db"))["v"] in (3, 4)
        if any(e.get("phase") == "migrating" for e in world.journal()):
            assert holders, "the restore moved the database aside, it did not delete it"
        if update_cut != "staged":
            assert world.journal()[-1]["phase"] == "rolled-back"
    assert world.active, (
        "the service is RUNNING at the end (the fake's state), whichever road was taken"
    )
    assert support_files(world) == expected_support("v2" if tag == "v2" else "v1"), (
        "the support files are whole and of the release that runs"
    )


def cut_the_update(world: World, mode: str, update_cut: str) -> None:
    """The update dies at `update_cut`; `power` loses everything not fsynced, `kill` only ends the updater (the page cache survives)."""
    world.cut = update_cut.split("+")[0]
    write_new = world.fs.write_new

    def torn(path: Path, data: bytes, mode: int = 0o600) -> None:
        inside = "IN-PROGRESS" in path.name
        write_new(path, b"" if inside else data, mode)
        if inside:
            raise PowerCut("inside-in-progress")

    if update_cut == "inside-in-progress":
        world.fs.write_new = torn  # type: ignore[method-assign]
    with pytest.raises(PowerCut):
        world.update_new()
    world.fs.write_new = write_new  # type: ignore[method-assign]
    if mode == "power":
        world.power_cut(persist=(XD,) if update_cut.endswith("+kept") else ())
    else:
        world.held.clear()
        world.cut = None


# The power-cut matrix runs `service update` about 2000 times (and its case list is built in the collection of every worker). There it
# shares ONE parser object instead of building it per call (2000 builds of 15 subcommands were most of its parse cost): `parse_args` keeps
# no state in the parser (no append or count action, no mutable default, no custom Action; a fresh Namespace each call). Every other test
# here, and `test_the_happy_path_calls_exactly_the_update_steps_in_order` in particular, runs the real per-call `build_parser()` path.
_SHARED_PARSER = service_cmd.build_parser()


def power_cut_cases() -> list:
    """Every update step x every recovery step x both kinds of cut, generated from the code's own step lists. A recovery cut is only a case when the recovery that follows that update cut
    TAKES that step: on any other step the cut never fires and the case is the case without a recovery cut (CL-635: 392 of 714 were; probed once per update cut, so a new step is still covered)."""
    cases = []
    with (
        pytest.MonkeyPatch.context() as patch
    ):  # the autouse fixture of the tests is not running yet
        patch.setattr(service_cmd, "_tool", lambda candidates, _what: candidates[0])
        patch.setattr(service_cmd, "build_parser", lambda: _SHARED_PARSER)
        for mode in ("power", "kill"):
            for update_cut in UPDATE_CUTS:
                world = World(key=STEP_PROBE_KEY)
                cut_the_update(world, mode, update_cut)
                world.seen.clear()
                assert world.update() == 0
                taken = set(world.seen)
                cases += [
                    pytest.param(
                        mode, update_cut, recovery_cut, id=f"{mode}-{update_cut}-{recovery_cut}"
                    )
                    for recovery_cut in RECOVERY_CUTS
                    if recovery_cut is None or recovery_cut in taken
                ]
    return cases


@pytest.mark.parametrize(("mode", "update_cut", "recovery_cut"), power_cut_cases())
def test_power_cut_at_every_step_of_the_update_and_of_its_recovery(
    mode: str, update_cut: str, recovery_cut: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`power`: the machine loses power (everything not fsynced is lost). `kill`: only the updater dies (the page cache survives, so a pointer that was renamed but never fsynced is
    LIVE but not durable); the recovery that follows must make it durable before it starts anything, and a power cut after that must not lose it."""
    monkeypatch.setattr(service_cmd, "build_parser", lambda: _SHARED_PARSER)  # see `_SHARED_PARSER`
    world = World()
    cut_the_update(world, mode, update_cut)
    check_survival(world)
    assert mid_support(world)
    live_pointer = world.pointer()
    if recovery_cut is not None:
        world.cut = recovery_cut
        try:
            assert world.update() == 0
        except PowerCut:
            covered.add(recovery_cut)
            world.power_cut()
            check_survival(world)
            if live_pointer == "v2" and recovery_cut in (
                "support-installed",
                "manifest-updated",
                "in-progress-removed",
                "units-started",
            ):
                assert world.pointer() == "v2", (
                    "forward recovery makes the pointer durable BEFORE it starts or finishes anything"
                )
        world.cut = None
    reference = world.pointer()
    for _ in range(3):
        assert world.update() == 0
    end_state(world, reference, update_cut.split("+")[0])
    assert world.update() == 0 and world.pointer() == reference  # nothing left to do
    if (
        reference == "v2"
    ):  # and the way back is still there: the snapshot of THIS update brings the old release back
        archive = next(e["archive"] for e in world.journal() if e.get("archive"))
        assert restore(world, XS / "backup" / archive) == 0
        assert world.pointer() == "v1" and world.manifest()["release"] == OLD_RID and world.active
        assert world.database() == {"v": 3, "rows": ["old"], "audit": []}


def test_every_recovery_step_is_reachable_by_the_matrix() -> None:
    """Nothing in `RECOVERY_STEPS` is dead: the old road (with a restore) and the forward road, run once each, between them call every step."""
    reached: set[str] = set()
    for update_cut in ("candidate-done", "fsynced"):
        world = World()
        world.cut = update_cut
        with pytest.raises(PowerCut):
            world.update_new()
        world.power_cut()
        world.seen.clear()
        world.update()
        reached |= set(world.seen)
    assert set(service_update.RECOVERY_STEPS) <= reached, (
        set(service_update.RECOVERY_STEPS) - reached
    )


def asides(world: World) -> list[str]:
    return [n for n in world.fs.listdir(XD / "releases") if "-aside-" in n]


def test_after_a_cut_update_the_next_try_moves_the_half_folder_aside_and_works() -> None:
    world = World()
    for tries in (1, 2):  # cut twice within one second: each half folder keeps its own name
        world.cut = "staged"
        with pytest.raises(PowerCut):
            world.update_new()
        world.power_cut()
        assert world.update() == 0 and world.pointer() == "v1"
        assert len(asides(world)) == tries - 1
    said: list[str] = []
    assert world.update_new(out=said.append) == 0 and world.pointer() == "v2"
    kept = asides(world)
    assert len(kept) == 2 and all(
        world.fs.exists(XD / "releases" / name / "RELEASE") for name in kept
    )
    assert any("moved to" in line and "-aside-" in line for line in said)
    assert world.fs.exists(XD / "releases/v1/RELEASE")


def test_the_same_version_can_be_updated_to_again_after_going_back() -> None:
    world = World()
    assert world.update_new() == 0
    archive = next(n for n in world.fs.listdir(XS / "backup") if n.endswith(".tar"))
    assert restore(world, XS / "backup" / archive) == 0 and world.pointer() == "v1"
    assert world.update_new() == 0 and world.pointer() == "v2"
    assert len(asides(world)) == 1


@pytest.mark.parametrize("why", ["not made by an update", "cannot be moved", "runs"])
def test_a_folder_that_stays_in_the_way_is_not_touched_and_the_answer_says_what_to_do(
    why: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World()
    world.fs.put(XD / "releases/v2/mine", "stays")
    if why != "not made by an update":
        world.fs.put(XS / "update/journal", json.dumps({"id": "a", "phase": "staging", "tag": "v2"}) + "\n")  # fmt: skip
    if why == "runs":
        world.fs.unlink(XD / "current")
        world.fs.link(XD / "current", "releases/v2")
    if why == "cannot be moved":
        monkeypatch.setattr(world.fs, "rename", Mock(side_effect=PermissionError()))
    world.fs.sync_all()
    said: list[str] = []
    assert world.update_new(out=said.append) == 6
    captured = capsys.readouterr()
    text = "\n".join(said) + captured.out + captured.err
    assert world.fs.exists(XD / "releases/v2/mine") and not asides(world)
    assert ("crewhub service status" if why == "runs" else f"mv {XD}/releases/v2 {XD}/releases/v2-aside-") in text  # fmt: skip
    assert world.active


# ================================================================================================================ restore
BK = Path("/bk")


def snapshot_folder(
    world: World,
    name: str = "state-20261026-000000-daily",
    rows: tuple[str, ...] = ("snap",),
    version: int = 3,
    good_sums: bool = True,
    files: tuple[str, ...] = (),
) -> Path:
    db = json.dumps({"v": version, "rows": list(rows), "audit": [], "files": list(files)}).encode()
    world.fs.put(BK / name / "crewhub.db", db)
    world.fs.put(
        BK / name / "SHA256SUMS",
        f"{hashlib.sha256(db).hexdigest() if good_sums else '0' * 64}  crewhub.db\n",
    )
    world.fs.sync_all()
    return BK / name


def restore(world: World, path: Path, **over: object) -> int:
    if "unit_state" not in over:
        world.active = False  # the person stopped the service first, as restore demands
    return service_cmd.main(["service", "restore", str(path)], world.deps(**over))


def test_restore_refuses_while_the_service_runs_or_is_held_and_checks_the_source_first() -> None:
    world = World()
    folder = snapshot_folder(world)
    before = untouched(world)
    assert (
        restore(world, folder, unit_state=lambda _u: "active") == 6
    )  # it does not stop the service itself
    assert not [c for c in world.run.systemctl() if c[:1] == ["stop"]]
    world.held.add(7)  # anybody holds the owner lock
    assert restore(world, folder) == 6
    world.held.clear()
    assert restore(world, folder, isatty=lambda: False) == 6  # no terminal
    assert restore(world, folder, typed=lambda _q: "yes") == 6  # not the word
    assert (
        restore(world, snapshot_folder(world, "state-bad-daily", good_sums=False)) == 6
    )  # the sums do not match
    assert (
        restore(world, snapshot_folder(world, "state-newer-daily", version=99)) == 6
    )  # newer than the installed release knows
    world.fs.link(Path("/bk-link"), "bk")  # a link in the path of the source
    world.fs.sync_all()
    assert restore(world, Path("/bk-link") / "state-20261026-000000-daily") == 6
    assert restore(world, Path("/bk/no-such-thing")) == 6
    assert untouched(world) == before


def test_restore_moves_aside_deletes_nothing_and_applies_the_verified_bytes() -> None:
    world = World()
    folder = snapshot_folder(world)
    world.fs.put(XS / "state/crewhub.db-wal", "wal")
    world.fs.put(XS / "state/crewhub.db-shm", "shm")
    world.fs.put(XS / "state/crewhub.db-journal", "journal")  # it would damage the one that comes
    world.fs.sync_all()
    out: list[str] = []
    assert restore(world, folder, out=out.append) == 0
    assert world.database()["rows"] == ["snap"]
    aside = next(n for n in world.fs.listdir(XS / "backup") if n.startswith("replaced-"))
    kept = world.fs.tree_files(XS / "backup" / aside)
    parts = {f"crewhub.db{tail}" for tail in ("", "-journal", "-wal", "-shm")}
    assert parts | {"RESTORED-FROM"} <= set(kept) and json.loads(kept["crewhub.db"])["rows"] == [
        "old"
    ]
    assert world.starts() == 0 and any(
        "replaced-" in line for line in out
    )  # the service stays stopped
    # the source changed after it was verified: the staging copy is hashed while copied, so the swapped file is caught and moved aside, nothing is replaced
    world2 = World()
    folder2 = snapshot_folder(world2)
    real_copy = world2.fs.copy

    def swapped(src: Path, dst: Path, mode: int = 0o600) -> str:
        world2.fs.unlink(src)
        world2.fs.write_new(src, json.dumps({"v": 3, "rows": ["evil"], "audit": []}).encode())
        return real_copy(src, dst, mode)

    world2.fs.copy = swapped  # type: ignore[method-assign]
    assert restore(world2, folder2) == 6 and world2.database()["rows"] == ["old"]
    assert any(n.startswith("replaced-") for n in world2.fs.listdir(XS / "backup"))
    assert "failed-restore.db" in world2.fs.tree_files(
        XS
        / "backup"
        / next(n for n in world2.fs.listdir(XS / "backup") if n.startswith("replaced-"))
    )


@pytest.mark.parametrize("cut", service_restore.RESTORE_STEPS)
def test_a_restore_that_is_cut_can_simply_be_run_again(cut: str) -> None:
    world = World()
    folder = snapshot_folder(world)
    world.fs.put(XS / "uploads/b.txt", "added later")
    world.fs.sync_all()
    # a restore with uploads needs the archive shape: build one from the current state and restore that
    archive = world.snapshot(None, "v1", "a" * 40, IID)[0]
    world.fs.sync_all()
    world.fs.put(XS / "uploads/c.txt", "newer still")
    world.fs.sync_all()
    world.cut = cut
    with pytest.raises(PowerCut):
        restore(world, XS / "backup" / archive)
    world.power_cut()
    assert (
        restore(world, XS / "backup" / archive, now=lambda: 1_700_000_100.0) == 0
    )  # a stale `.restoring` is moved aside, never trusted, never an error
    assert world.database()["rows"] == ["old"] and sorted(world.fs.listdir(XS / "uploads")) == [
        "a.txt",
        "b.txt",
    ]
    holders = [n for n in world.fs.listdir(XS / "backup") if n.startswith("replaced-")]
    assert any(world.fs.exists(XS / "backup" / n / "uploads/c.txt") for n in holders), (
        "the uploads that were replaced are kept"
    )
    del folder


def test_restore_after_an_unhealthy_update_rolls_the_release_back_too() -> None:
    world = World()
    assert world.update_new() == 0 and world.pointer() == "v2"
    db = json.loads(world.fs.read_bytes(XS / "state/crewhub.db"))
    db["audit"] = ["2023-11-15T00:00:00Z", "2023-11-15T00:00:01Z"]  # written since the commit
    world.fs.db_write(XS / "state/crewhub.db", json.dumps(db).encode())
    archive = next(n for n in world.fs.listdir(XS / "backup") if n.startswith("crewhub-backup-"))
    world.run.calls.clear()
    out: list[str] = []
    assert restore(world, XS / "backup" / archive, out=out.append, now=lambda: 1_700_000_500.0) == 0
    assert (
        world.pointer() == "v1"
        and world.manifest()["release"] == OLD_RID
        and "previous" not in world.manifest()
    )
    assert (
        world.database() == {"v": 3, "rows": ["old"], "audit": []} and world.starts() == 1
    )  # THAT release is started
    assert any("2 audit rows" in line for line in out)
    world.power_cut()
    assert world.pointer() == "v1"  # the pointer switch was durable


V3_RID = "v3+" + "c" * 40


def launcher_accepts(world: World) -> bool:
    """The launcher's own rule (`crewhub_launch.run_ordinary`): no update under way, and the pointer names a release the manifest expects."""
    manifest = world.manifest()
    rid = {"v1": OLD_RID, "v2": NEW_RID, "v3": V3_RID}[world.pointer()]
    return not world.fs.exists(XS / "update/IN-PROGRESS") and rid in (
        manifest["release"],
        manifest.get("next"),
    )


def updated() -> tuple[World, Path]:
    """v2 runs, and the snapshot the update made. A version the launcher refuses does not answer."""
    world = World()
    assert world.update_new() == 0
    answers = world.health
    world.health = lambda port: answers(port) if launcher_accepts(world) else None  # type: ignore[method-assign]
    archive = next(n for n in world.fs.listdir(XS / "backup") if n.startswith("crewhub-backup-"))
    return world, XS / "backup" / archive


@pytest.mark.parametrize("mode", ["power", "kill"])
@pytest.mark.parametrize("cut", (*service_update.ROLLBACK_STEPS, *service_restore.RESTORE_STEPS))
def test_a_restore_that_goes_back_a_release_can_be_cut_anywhere_and_run_again(
    mode: str, cut: str
) -> None:
    """At every cut the launcher knows the release the pointer names, and the same restore again ends on the old release, started."""
    world, archive = updated()
    world.cut = cut
    with pytest.raises(PowerCut):
        restore(world, archive)
    if mode == "power":
        world.power_cut()
    world.cut = None
    world.held.clear()
    assert launcher_accepts(world)
    world.run.calls.clear()
    out: list[str] = []
    assert restore(world, archive, out=out.append, now=lambda: 1_700_000_500.0) == 0
    assert world.pointer() == "v1" and launcher_accepts(world)
    assert world.database() == {"v": 3, "rows": ["old"], "audit": []}
    manifest = world.manifest()
    assert manifest["release"] == OLD_RID and not {"previous", "next"} & manifest.keys()
    if cut != "rollback-settled":  # everything was back already, so there it is an ordinary restore
        assert any(f"restored and rolled back to {OLD_RID}" in line for line in out)
        assert world.starts() == 1


@pytest.mark.parametrize("source", ["the snapshot of the update", "a daily backup"])
@pytest.mark.parametrize("data", ["new", "put back"])
def test_a_pointer_that_went_back_without_the_manifest_is_put_right_by_a_restore(
    source: str, data: str
) -> None:
    """v2026.12.16.1 moved the pointer first: a cut there left the manifest on the new release, and a second restore said "restored" while nothing could start."""
    world, archive = updated()
    world.fs.unlink(XD / "current")
    world.fs.link(XD / "current", "releases/v1")
    if data == "put back":
        world.fs.db_write(
            XS / "state/crewhub.db", json.dumps({"v": 3, "rows": ["old"], "audit": []}).encode()
        )
    world.fs.sync_all()
    assert not launcher_accepts(world)
    daily = source == "a daily backup"
    assert restore(world, snapshot_folder(world) if daily else archive) == 0
    assert launcher_accepts(world) and world.manifest()["release"] == OLD_RID
    assert world.database()["rows"] == (["snap"] if daily else ["old"])
    assert world.active is not daily  # only the update's own snapshot starts the release


@pytest.mark.parametrize("room", [0, 1, 2, 3, 4])
def test_a_restore_that_does_not_fit_on_the_disk_leaves_the_version_alone(room: int) -> None:
    """The disk is full after `room` more files, and stays full: neither the pointer nor the manifest was touched, so nothing has to be written back."""
    world, archive = updated()
    before = world.fs.read_bytes(XC / "service.json")
    create, left = world.fs.create, [room]

    def full(path: Path, mode: int = 0o600) -> object:
        if not left[0]:
            raise OSError(errno.ENOSPC, "No space left on device")
        left[0] -= 1
        return create(path, mode)

    world.fs.create = full  # type: ignore[method-assign,assignment]
    assert restore(world, archive) == 6
    assert world.pointer() == "v2" and world.fs.read_bytes(XC / "service.json") == before
    assert world.database()["v"] == 4
    world.fs.create = create  # type: ignore[method-assign]
    assert restore(world, archive) == 0 and world.pointer() == "v1" and launcher_accepts(world)


def to_v3(world: World, **over: object) -> int:
    data = tarball({**support_members("v3"), "RELEASE": b"version=v3\ncommit=" + b"c" * 40 + b"\n"})
    name = "crewhub-loops-v3.tar.gz"
    world.fs.put(world.dl / name, data)
    world.fs.put(world.dl / "SHA256SUMS", f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    world.fs.sync_all()
    return world.update(str(world.dl / name), **over)


HALF = {  # what a cut restore from v2 to v1 can leave: the pointer, and what the manifest says besides
    "the manifest only": ("v2", {"release": OLD_RID, "next": NEW_RID, "previous": OLD_RID}),
    "the manifest and the pointer": (
        "v1",
        {"release": OLD_RID, "next": NEW_RID, "previous": OLD_RID},
    ),
    "the pointer only, by v2026.12.16.1": ("v1", {"release": NEW_RID, "previous": OLD_RID}),
}


@pytest.mark.parametrize("half", HALF)
@pytest.mark.parametrize("ends", ["well", "refused", "candidate-done", "migrated-journaled"])
def test_an_update_after_a_restore_that_was_cut_off_can_always_go_back(
    half: str, ends: str
) -> None:
    """The data is still that of v2, so v2 is the version an update to v3 comes from, and the one that is back when it fails or is cut."""
    world, _archive = updated()
    pointer, names = HALF[half]
    world.fs.unlink(XD / "current")
    world.fs.link(XD / "current", f"releases/{pointer}")
    manifest = {k: v for k, v in world.manifest().items() if k not in ("release", "previous")}
    world.fs.put(XC / "service.json", json.dumps({**manifest, **names}))
    world.fs.sync_all()
    data, answers = world.database(), world.health
    world.health = lambda port: (  # type: ignore[method-assign]
        {"ok": True, "installId": IID, "releaseId": V3_RID}
        if world.pointer() == "v3" and launcher_accepts(world)
        else answers(port)
    )
    if ends == "well":
        assert to_v3(world) == 0
        assert world.pointer() == "v3" and world.manifest()["previous"] == NEW_RID
    elif ends == "refused":
        assert to_v3(world, run_candidate=lambda *_a: 1) == 6
    else:
        world.cut = ends
        with pytest.raises(PowerCut):
            to_v3(world)
        world.power_cut()
        assert world.update() == 0
    if ends != "well":
        assert world.pointer() == "v2" and world.manifest()["release"] == NEW_RID
        assert world.database() == data
    assert launcher_accepts(world) and world.active


def test_a_restore_never_says_it_went_back_when_the_old_release_does_not_answer() -> None:
    world, archive = updated()
    out: list[str] = []
    assert restore(world, archive, out=out.append, health=lambda _port: None) == 1
    assert not any("restored and rolled back" in line for line in out)
    assert any(line.startswith("RED: ") and OLD_RID in line for line in out)


@pytest.mark.parametrize("cut", ["not cut", "after the pointer"])
def test_the_way_back_of_an_update_without_its_committed_line(cut: str) -> None:
    """A recovered update whose release does not come up has neither `committed` nor `done`; and the restore of it can have been cut off by v2026.12.16.1."""
    world, archive = updated()
    lines = [e for e in world.journal() if e["phase"] not in ("committed", "done")]
    world.fs.unlink(XS / "update/journal")
    world.fs.write_new(XS / "update/journal", "".join(json.dumps(e) + "\n" for e in lines).encode())
    if cut == "after the pointer":
        world.fs.unlink(XD / "current")
        world.fs.link(XD / "current", "releases/v1")
    world.fs.sync_all()
    out: list[str] = []
    assert restore(world, archive, out=out.append) == 0
    assert any(f"restored and rolled back to {OLD_RID}" in line for line in out)
    assert world.pointer() == "v1" and launcher_accepts(world)


def empty_mark(cut: str = "in-progress-written", journal: bytes = b"") -> World:
    """An update that was killed at `cut`, with an EMPTY mark: at the first cut this is what v2026.12.16.1 could leave."""
    world = World()
    cut_the_update(world, "kill", cut)
    world.fs.unlink(XS / "update/IN-PROGRESS")
    world.fs.write_new(XS / "update/IN-PROGRESS", b"")
    world.fs.append(XS / "update/journal", journal)
    world.fs.sync_all()
    return world


@pytest.mark.parametrize("road", ["update", "update with the release", "restore"])
@pytest.mark.parametrize("asked", [False, True])
def test_an_empty_mark_of_an_update_that_changed_nothing_is_cleared(road: str, asked: bool) -> None:
    """`asked`: v2026.12.16.1 was asked to finish it: it closed the journal and left the mark, and every command named the other."""
    world = empty_mark()
    if asked:
        service_update.journal_add(
            world.deps(), service_cmd.Layout(HOME), world.journal()[-1]["id"], "rolled-back"
        )
    out: list[str] = []
    if road == "restore":
        assert restore(world, snapshot_folder(world), out=out.append) == 0
        assert world.database()["rows"] == ["snap"]
    else:
        assert (world.update if road == "update" else world.update_new)(out=out.append) == 0
        assert world.pointer() == ("v1" if road == "update" else "v2")
    assert launcher_accepts(world)
    assert any("crewhub service start" in line for line in out)
    assert world.update_new() == (0 if road != "update with the release" else 6)
    assert world.pointer() == "v2" and world.active


NOT_PROVEN = {
    "a later phase": ("ports-closed", b""),
    "a migrated database": ("migrated-journaled", b""),
    "the new pointer": ("fsynced", b""),
    "a line that cannot be read": ("in-progress-written", b'{"id": "x", "pha'),
    "another update": ("in-progress-written", b'{"id": "x", "phase": "stopped"}\n'),
}


@pytest.mark.parametrize("why", [*NOT_PROVEN, "a newer database", "a token", "no journal"])
def test_an_empty_mark_stays_when_the_disk_does_not_prove_that_nothing_changed(why: str) -> None:
    world = empty_mark(*NOT_PROVEN.get(why, ("in-progress-written", b"")))
    if why == "a newer database":
        world.fs.db_write(XS / "state/crewhub.db", json.dumps({"v": 4, "rows": []}).encode())
    elif why == "a token":
        world.fs.write_new(XS / "update/candidate-token", b"{}")
    elif why == "no journal":
        world.fs.unlink(XS / "update/journal")
    folder = snapshot_folder(world)
    world.active = False
    before = untouched(world)
    assert world.update() == world.update_new() == restore(world, folder) == 6
    assert untouched(world) == before and world.fs.exists(XS / "update/IN-PROGRESS")
    assert not world.active and not world.held


def test_a_key_comparison_that_raises_never_changes_the_restores_outcome() -> None:
    """CL-725 (review round 1): the key lines run after the restore is applied. Whatever goes wrong while comparing (here: an unexpected
    exception), the person gets the fixed could-not-be-compared line with the file names, never the exception's text, and the command ends
    exactly as without it: the rollback restore still starts the previous release and exits 0."""
    world = World()
    assert world.update_new() == 0 and world.pointer() == "v2"
    world.fs.put(XC / "secrets/agent-builder.key", "x")
    world.fs.put(XC / "secrets/host-box.key", "x")
    world.fs.sync_all()

    def broken(*_a: object) -> None:
        raise RuntimeError("SECRET-LOOKING-TEXT")

    world.db.keys_known = broken  # type: ignore[attr-defined]
    archive = next(n for n in world.fs.listdir(XS / "backup") if n.startswith("crewhub-backup-"))
    world.run.calls.clear()
    out: list[str] = []
    assert restore(world, XS / "backup" / archive, out=out.append, now=lambda: 1_700_000_500.0) == 0
    assert world.pointer() == "v1" and world.starts() == 1, (
        "the previous release is started, as on main"
    )
    assert (
        "keys: these key files of this computer could not be compared with the restored database:"
        " agent-builder.key, host-box.key. Stop and ask before you start the service"
        f" ({service_restore.KEYS_DOC})"
    ) in out
    assert not any("SECRET-LOOKING-TEXT" in line or "RuntimeError" in line for line in out)


def test_a_user_write_after_a_finished_update_is_never_restored_over() -> None:
    world = World()
    assert world.update_new() == 0
    db = world.database()
    db["rows"].append("written by a person")
    world.fs.db_write(XS / "state/crewhub.db", json.dumps(db).encode())
    assert (
        world.update() == 0
        and "written by a person" in world.database()["rows"]
        and world.pointer() == "v2"
    )


def test_a_server_still_answering_after_the_stop_aborts_the_update_and_a_damaged_migrated_database_is_rolled_back() -> (
    None
):
    world = World()
    before = untouched(world)
    assert (
        world.update_new(ports_open=lambda _p: [8420]) == 6
    )  # not this service stopping: nothing is changed
    assert (
        world.pointer() == "v1" and world.starts() == 1 and not world.fs.exists(XD / "releases/v2")
    )
    assert {k: v for k, v in untouched(world).items() if "backup" not in k} == {
        k: v for k, v in before.items() if "backup" not in k
    }
    world2 = World()

    def damaging(_launcher: Path, _rid: str, _lock: int, _held: int | None) -> int:
        world2.fs.db_write(
            XS / "state/crewhub.db",
            json.dumps({"v": 4, "rows": ["old", "migrated"], "audit": [], "ok": False}).encode(),
        )
        return 0  # the schema is the new one but the database fails its own integrity check

    assert world2.update_new(run_candidate=damaging) == 6
    assert world2.pointer() == "v1" and world2.database() == {
        "v": 3,
        "rows": ["old"],
        "audit": [],
    }  # the snapshot is back, the old release runs again
    assert world2.journal()[-1]["phase"] == "rolled-back"


# ================================================================================================================ the r2 delta (outside review r2 on #1062)
def uploads_tar(files: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for member, data in files.items():
            info = tarfile.TarInfo(member)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def uploads_archive(
    world: World, files: dict[str, bytes], name: str = "uploads-20261026-000000.tar"
) -> Path:
    data = uploads_tar(files)
    world.fs.put(BK / name, data)
    world.fs.put(BK / (name + ".sha256"), f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    world.fs.sync_all()
    return BK / name


def test_restore_applies_the_verified_uploads_not_whatever_the_source_became() -> None:
    world = World()
    path = uploads_archive(world, {"a.txt": b"verified"})
    real_copy = world.fs.copy

    def swap_after_the_copy(src: Path, dst: Path, mode: int = 0o600) -> str:
        sha = real_copy(src, dst, mode)  # the private copy is made and hashed ...
        world.fs.unlink(
            src
        )  # ... then the source is swapped: a second open by name would read this
        world.fs.write_new(src, b"not even a tar")
        return sha

    world.fs.copy = swap_after_the_copy  # type: ignore[method-assign]
    assert restore(world, path) == 0
    assert world.fs.read_bytes(XS / "uploads/a.txt") == b"verified"
    # swapped BEFORE the copy: the hash of the copy is not the verified one, and nothing is replaced
    other = World()
    path2 = uploads_archive(other, {"a.txt": b"verified"})
    real2 = other.fs.copy

    def swap_before_the_copy(src: Path, dst: Path, mode: int = 0o600) -> str:
        other.fs.unlink(src)
        other.fs.write_new(
            src, uploads_tar({"a.txt": b"someone else's bytes"})
        )  # a perfectly good tar, but not the verified one
        return real2(src, dst, mode)

    other.fs.copy = swap_before_the_copy  # type: ignore[method-assign]
    assert restore(other, path2) == 6
    assert other.fs.read_bytes(XS / "uploads/a.txt") == b"hello"


def backup_archive(
    world: World, uploads: dict[str, bytes] | bytes, files: tuple[str, ...] = ()
) -> Path:
    """A `crewhub-backup-*.tar` of the real format whose database says rows ["new"] and whose uploads.tar holds `uploads` (a dict of files, or the raw bytes of a hand-made tar)."""
    db = json.dumps({"v": 3, "rows": ["new"], "audit": [], "files": list(files)}).encode()
    up = uploads if isinstance(uploads, bytes) else uploads_tar(uploads)
    parts = {
        "crewhub.db": {"sha256": hashlib.sha256(db).hexdigest(), "size": len(db)},
        "uploads.tar": {"sha256": hashlib.sha256(up).hexdigest(), "size": len(up)},
    }
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in (
            ("crewhub.db", db),
            ("uploads.tar", up),
            ("BACKUP.json", json.dumps({"schema": 1, "user_version": 3, "parts": parts}).encode()),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    world.fs.put(BK / "crewhub-backup-v1-20261026T000000Z.tar", out.getvalue())
    world.fs.sync_all()
    return BK / "crewhub-backup-v1-20261026T000000Z.tar"


def said_before_the_word(world: World, path: Path) -> str:
    """What a restore says about uploaded files before it asks for the word; the word is not given, so nothing may change."""
    out: list[str] = []
    before = untouched(world)

    def typed(_question: str) -> str:
        assert untouched(world) == before
        out.append("ASKED")
        return "no"

    assert restore(world, path, out=out.append, typed=typed) == 6
    lines = out[: out.index("ASKED")]
    return "\n".join(line for line in lines if "uploaded file" in line)


FILE, OTHER = "2026/10/at_A", "intake/2026/10/at_B"


@pytest.mark.parametrize(
    ("held", "says"),
    [
        ((FILE, OTHER), ""),
        (
            ("./" + FILE, "intake/.aside/2026-10-20/2026/10/at_B"),
            "",
        ),  # set aside: comes back itself
        ((FILE,), "holds 1 of the 2 uploaded files that "),
        ((), "holds 0 of the 2 uploaded files that "),
    ],
)
def test_a_restore_says_beforehand_which_uploaded_files_would_be_missing(
    held: tuple[str, ...], says: str
) -> None:
    files = dict.fromkeys(held, b"x")
    world = World()
    said = said_before_the_word(world, backup_archive(world, files, (FILE, OTHER)))
    assert said == (says and f"This backup {says}its database knows.")

    world = World()  # only uploads: the database that stays says which there are
    database = json.dumps({"v": 3, "rows": ["old"], "audit": [], "files": [FILE, OTHER]})
    world.fs.put(XS / "state/crewhub.db", database)
    said = said_before_the_word(world, uploads_archive(world, files))
    assert said == (says and f"This backup {says}the database here knows.")

    world = World()  # only the database: the uploads folder stays, here one on another disk
    world.fs.unlink(XS / "uploads/a.txt")
    world.fs.rmdir(XS / "uploads")
    world.fs.link(XS / "uploads", "/disk/uploads")
    for name in held:
        world.fs.put(Path("/disk/uploads") / name, "x")
    said = said_before_the_word(world, snapshot_folder(world, files=(FILE, OTHER)))
    assert said == (
        says
        and "This backup holds only the database, no uploaded files. The uploads folder here stays as "
        f"it is: it has {len(held)} of the 2 uploaded files that the database in this backup knows."
    )


def test_a_restore_goes_on_when_the_uploaded_files_cannot_be_counted() -> None:
    world = World()
    world.fs.unlink(XS / "state/crewhub.db")  # no database here, so no list to compare with
    said = said_before_the_word(world, uploads_archive(world, {"a.txt": b"x"}))
    assert (
        said == "It could not be checked whether uploaded files will be missing after this restore."
    )
    assert restore(world, BK / "uploads-20261026-000000.tar") == 0


@pytest.mark.parametrize("there", ["folder", "file", "link", "link to nothing"])
def test_the_count_before_a_restore_never_removes_what_was_there(
    there: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The name of its own temporary folder is taken: it is refused, and nothing goes."""
    world = World()
    archive = backup_archive(world, {}, (FILE,))
    monkeypatch.setattr(service_restore.secrets, "token_hex", lambda _n: "taken")
    taken = XS / "backup/.work-taken"
    world.fs.put(Path("/mine/crewhub.db"), "mine")
    if there == "folder":
        world.fs.put(taken / "crewhub.db", "mine")
    elif there == "file":
        world.fs.put(taken, "mine")
    else:
        world.fs.link(taken, "/mine" if there == "link" else "/nowhere")
    world.fs.rmtree = removed = Mock()  # type: ignore[method-assign]
    before, target = world.fs.tree_files(Path("/")), world.fs.readlink(taken)
    said = said_before_the_word(world, archive)
    assert said == service_restore.UNCOUNTED
    assert not removed.called and world.fs.tree_files(Path("/")) == before
    assert world.fs.readlink(taken) == target and world.fs.exists(taken)


def test_the_count_before_a_restore_removes_only_the_folder_it_just_made() -> None:
    world = World()
    sources = [
        backup_archive(world, {}, (FILE,)),
        uploads_archive(world, {}),
        snapshot_folder(world, files=(FILE,)),
    ]
    world.fs.mkdir = made = Mock(wraps=world.fs.mkdir)  # type: ignore[method-assign]
    world.fs.rmtree = removed = Mock(wraps=world.fs.rmtree)  # type: ignore[method-assign]
    for source in sources:
        said_before_the_word(world, source)
    ((work, _mode),) = [call.args for call in made.call_args_list]  # only an archive needs one
    assert [call.args for call in removed.call_args_list] == [(work,)]
    assert work.parent == XS / "backup" and work.name.startswith(".work-")


def test_a_backup_whose_uploads_hold_a_refused_name_is_refused_before_the_database_moves() -> None:
    """CL-650: the names inside uploads.tar are judged with the rest of the source, so the restore never ends with the database replaced and the uploads refused. The writer's rule is the reader's."""
    world = World()
    bad = backup_archive(world, {"a.txt": b"fine", "bad\nname": b"x"})
    before = untouched(world)
    assert restore(world, bad) == 6
    assert untouched(world) == before and world.database()["rows"] == ["old"]  # nothing moved
    assert not world.fs.exists(XS / "update")  # no update journal was made or touched
    other = World()
    assert restore(other, backup_archive(other, {"a.txt": b"fine"})) == 0
    assert other.database()["rows"] == ["new"]
    assert (
        other.fs.read_bytes(XS / "uploads/a.txt") == b"fine"
    )  # the good archive's uploads are what is restored
    assert not service_backup.member_name_ok("bad\nname") and not service_backup.member_name_ok(
        "../x"
    )


def test_an_archive_that_fails_while_its_uploads_are_staged_replaces_nothing() -> None:
    """CL-650 (outside review round 1): two members named a.txt pass the inspection (each name is fine alone) and fail the exclusive create while the uploads are extracted: the database is still the old one and the old uploads stay, because nothing live moves until everything new is staged."""
    world = World()
    two = io.BytesIO()
    with tarfile.open(fileobj=two, mode="w") as tar:
        for data in (b"one", b"two"):
            info = tarfile.TarInfo("a.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    db, uploads = world.fs.read_bytes(XS / "state/crewhub.db"), world.fs.tree_files(XS / "uploads")
    assert restore(world, backup_archive(world, two.getvalue())) == 6
    assert (
        world.database()["rows"] == ["old"] and world.fs.read_bytes(XS / "state/crewhub.db") == db
    )
    assert world.fs.tree_files(XS / "uploads") == uploads


def test_the_built_release_is_durable_before_the_journal_moves_on() -> None:
    world = World()
    world.cut = "in-progress-written"  # the journal has its `begin` line now
    with pytest.raises(PowerCut):
        world.update_new()
    world.power_cut()
    assert world.built("v2"), (
        "venv, .venv-ok and .tree-sha256 survived the cut that came right after the build"
    )


def test_forward_recovery_refuses_a_release_without_its_environment_proof() -> None:
    world = World()
    world.cut = "fsynced"
    with pytest.raises(PowerCut):
        world.update_new()
    world.power_cut()
    world.fs.unlink(XD / "releases/v2/.venv-ok")
    world.fs.sync_all()
    assert world.update() == 6
    assert not world.active and world.fs.exists(XS / "update/IN-PROGRESS") and not world.held
    assert (
        world.pointer() == "v2" and world.database()["v"] == 4
    )  # nothing restored over writes, nothing started on a half release


@pytest.mark.parametrize("mode", ["power", "kill"])
def test_a_token_left_by_a_cut_never_blocks_the_next_update(mode: str) -> None:
    world = World()
    world.cut = "token-written"
    with pytest.raises(PowerCut):
        world.update_new()
    if mode == "power":
        world.power_cut()
    else:
        world.held.clear()
        world.cut = None
    assert world.fs.exists(XS / "update/candidate-token")
    assert world.update() == 0 and not world.fs.exists(
        XS / "update/candidate-token"
    )  # the recovery (old road) consumed it
    assert world.update_new() == 0 and world.pointer() == "v2" and world.active
    forward = World()  # and on the forward road
    forward.cut = "fsynced"
    with pytest.raises(PowerCut):
        forward.update_new()
    forward.held.clear()
    forward.cut = None
    forward.fs.write_new(XS / "update/candidate-token", b"{}")
    assert forward.update() == 0 and not forward.fs.exists(XS / "update/candidate-token")


def test_a_relative_path_is_made_absolute_before_the_walk_for_update_and_restore() -> None:
    world = World()
    assert (
        world.update("crewhub-loops-v2.tar.gz", cwd=lambda: Path("/dl")) == 0
        and world.pointer() == "v2"
    )
    other = World()
    snapshot_folder(other)
    assert restore(
        other, Path("state-20261026-000000-daily"), cwd=lambda: BK
    ) == 0 and other.database()["rows"] == ["snap"]


def test_a_backup_that_fails_puts_the_old_release_back_and_changes_nothing() -> None:
    world = World()
    before = untouched(world)

    def failing(_lay, _version, _commit, _iid):  # noqa: ANN001, ANN202
        raise service_backup.BackupFailed("the database cannot be read to see its schema")

    assert world.update_new(snapshot=failing) == 6
    assert (
        world.active
        and world.pointer() == "v1"
        and not world.fs.exists(XS / "update/IN-PROGRESS")
        and not world.fs.exists(XD / "releases/v2")
    )
    assert world.journal()[-1]["phase"] == "rolled-back" and not world.held
    assert untouched(world) == before
    assert world.update_new() == 0 and world.pointer() == "v2"  # and the next update is not blocked


def test_a_refused_backup_says_the_count_the_rule_and_the_command_and_the_update_names_it_as_the_reason(
    tmp_path: Path,
) -> None:
    """CL-662: the sentence has the count, the rule in words and the one command that lists the names (and no name); the update shows the backup's own sentence."""
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / "bad\nname.txt").write_text("x")
    with pytest.raises(service_backup.BackupFailed) as refused:
        service_backup._uploads_tar(uploads, tmp_path / "out.tar")
    text = str(refused.value)
    assert text == service_backup.refusal_text(1) and text.startswith("1 file names")
    assert (
        "relative" in text
        and "exactly '..'" in text
        and "the letters a-z and A-Z, the digits 0-9, spaces and . _ @ + = , ~ -" in text
    )
    assert service_backup.member_name_ok("a..b") and not service_backup.member_name_ok(
        "x/../y"
    )  # what the sentence says is what the rule does
    assert "crewhub service backup --list-names" in text and "bad" not in text
    world = World()
    said: list[str] = []

    def failing(_lay, _version, _commit, _iid):  # noqa: ANN001, ANN202
        raise service_backup.BackupFailed(service_backup.refusal_text(2))

    assert world.update_new(snapshot=failing, out=said.append) == 6
    assert any("outside what a restore accepts" in line for line in said)


def test_a_failed_start_is_not_a_finished_update_and_is_retried_until_it_runs() -> None:
    world = World()
    world.start_fails = True
    assert world.update_new() == service_cmd.EXIT_RED  # committed, but nothing runs
    assert world.pointer() == "v2" and not world.active
    assert world.journal()[-1]["phase"] != "done" and not world.fs.exists(XS / "update/IN-PROGRESS")
    assert (
        world.update() == service_cmd.EXIT_RED and not world.active
    )  # the retry fails too: red again, the journal stays open
    assert world.journal()[-1]["phase"] != "done"
    world.start_fails = False
    assert world.update() == 0 and world.active  # the retry runs it
    assert world.journal()[-1]["phase"] == "done"
    assert world.update() == 0  # nothing left pending
    # the old road: the recovery brought the old release back but systemd cannot start it
    old = World()
    old.cut = "candidate-done"
    with pytest.raises(PowerCut):
        old.update_new()
    old.power_cut()
    old.start_fails = True
    assert (
        old.update() == service_cmd.EXIT_RED
        and not old.active
        and old.journal()[-1]["phase"] != "rolled-back"
    )
    old.start_fails = False
    assert (
        old.update() == 0
        and old.active
        and old.journal()[-1]["phase"] == "rolled-back"
        and old.database()["v"] == 3
    )


# ================================================================================================================ support files (outside review r1 on #1069)
def test_an_update_installs_the_changed_support_files_of_the_new_release_before_it_starts_anything() -> (
    None
):
    """The launcher in XD/bin and its siblings, and our unit files, are the NEW release's after the update, written only where they differ, our units only (a unit the person
    edited, without our mark, is left), systemd told to re-read, the inventory's hashes refreshed."""
    world = World()
    world.fs.put(
        UNITS / "crewhub-backup.service", "# written by somebody else\n[Service]\n"
    )  # not ours: no mark
    world.fs.sync_all()
    replaced: list[str] = []
    real_rename = world.fs.rename

    def spy(src: Path, dst: Path, *, overwrite: bool = False) -> None:
        replaced.append(dst.name)
        real_rename(src, dst, overwrite=overwrite)

    world.fs.rename = spy  # type: ignore[method-assign]
    at_start: list[int] = []
    base_run = world.run

    def watch(argv: list[str], **kw: object):  # noqa: ANN202
        if argv[0].endswith("systemctl") and argv[2:3] == ["start"]:
            at_start.append(len(replaced))
        return base_run(argv, **kw)

    assert world.update_new(run=watch) == 0
    assert world.fs.read_bytes(XD / "bin/crewhub-launch") == bin_text("v2", "crewhub_launch.py")
    assert world.fs.read_bytes(XD / "bin/crewhub-wait-ready") == bin_text(
        "v2", "crewhub_wait_ready.py"
    )
    assert world.fs.read_bytes(UNITS / "crewhub.service") == unit_text("v2", "crewhub.service")
    assert (
        world.fs.read_bytes(UNITS / "crewhub-backup.service")
        == b"# written by somebody else\n[Service]\n"
    ), "a unit that is not ours is never written"
    assert "service_backup.py" not in replaced and "crewhub-backup.timer" not in replaced, (
        "an unchanged file is not rewritten"
    )
    assert "crewhub-launch" in replaced and "crewhub.service" in replaced
    assert [c for c in base_run.systemctl() if c[:1] == ["daemon-reload"]], (
        "systemd re-reads the changed units"
    )
    assert at_start and at_start[-1] >= replaced.index("crewhub.service") + 1, (
        "the support files were in place when the units were started"
    )
    inventory = json.loads(world.fs.read_bytes(XC / "install-inventory.json"))
    hashes = {f["path"]: f["sha256"] for f in inventory["files"]}
    assert (
        hashes[str(XD / "bin/crewhub-launch")]
        == hashlib.sha256(bin_text("v2", "crewhub_launch.py")).hexdigest()
    )
    assert (
        hashes[str(UNITS / "crewhub.service")]
        == hashlib.sha256(unit_text("v2", "crewhub.service")).hexdigest()
    )
    assert str(UNITS / "crewhub-backup.service") not in hashes
    assert (
        hashlib.sha256(world.fs.read_bytes(XC / "install-inventory.json")).hexdigest()
        == world.manifest()["inventory_sha256"]
    )


def test_a_cut_at_the_support_step_leaves_the_new_files_durable() -> None:
    world = World()
    world.cut = "support-installed"
    with pytest.raises(PowerCut):
        world.update_new()
    world.power_cut()
    assert world.pointer() == "v2"
    assert support_files(world) == expected_support("v2"), (
        "written, fsynced and their folders fsynced before the step is reported"
    )
    assert world.update() == 0 and world.active


def test_a_plugin_the_new_release_would_not_run_stops_the_update_before_anything_stops(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CL-915: the old release keeps serving, and there is no option to go on."""
    world = World()
    check = "crewhub_loops.plugins.check"
    for code, why in ((5, "would not run every plugin"), (4, "would not start"), (2, "could not")):
        world.run.when_has(check, "--no-offer", code=code, out="crewhub-plugin-check: the why\n")
        assert world.update_new() != 0
        said = capsys.readouterr().err
        assert why in said and "the why" in said
        assert "The old release and its data were not touched" in said
        assert world.active and world.pointer() == "v1" and world.seen == []
        assert not world.fs.exists(XD / "releases/v2") and world.database()["rows"] == ["old"]
    world.run.when_has(check, out="crewhub-plugin-check: 5 fit\n")
    assert world.update_new() == 0 and world.pointer() == "v2"
    # no database yet: the plugins themselves are still judged
    world = World()
    world.fs.unlink(XS / "state/crewhub.db")
    world.run.when_has(check, "--no-database", code=5, out="crewhub-plugin-check: the why\n")
    assert world.update_new() != 0 and world.active and world.pointer() == "v1"


@pytest.mark.parametrize(("sdk", "old_format"), [(1, True), (2, False)])
def test_a_plugin_that_is_not_in_the_new_release_stops_the_update_unless_it_is_left_out(
    sdk: int, old_format: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-937: a plugin put into the installed release by hand."""
    lists = INSTALL_SH.replace('"infra")', '"infra", "plugins")').encode()
    world = World(tarball({"install.sh": lists, "plugins/hello/plugin.json": b'{"sdk": 2}'}))
    plugins = XD / "releases/v1/plugins"
    for name, text in (
        ("hello/plugin.json", '{"sdk": 2}'), ("notes/plugin.json", f'{{"sdk": {sdk}}}'), ("intake/migrations/1.sql", ""), ("ruff.toml", ""),
    ):  # fmt: skip
        world.fs.put(plugins / name, text)
    world.fs.sync_all()
    building = Mock()
    assert world.update_new(build=building) == 6
    said = capsys.readouterr().err
    assert "notes: it is not part of the new version" in said and "--leave-out notes" in said
    assert ("old format (sdk 1; the new version uses sdk 2)" in said) is old_format
    assert "hello:" not in said and "intake" not in said
    assert "stays in the database" in said and "What the maker of the plugin must do" in said
    assert not building.called and world.active and world.seen == []
    assert world.pointer() == "v1" and not world.fs.exists(XD / "releases/v2")
    # the wrong name does not help; the right one goes on, and says it again at the end
    out: list[str] = []
    archive = str(world.dl / "crewhub-loops-v2.tar.gz")
    assert world.update(archive, "--leave-out", "hello", out=out.append) == 6
    assert "plugin hello: nothing to leave out" in out
    assert world.update(archive, "--leave-out", "notes", out=out.append) == 0
    assert world.pointer() == "v2" and "notes" in out[-1]
    assert world.fs.exists(plugins / "notes/plugin.json")


def test_an_update_that_stood_still_never_removes_the_release_another_one_made_active() -> None:
    """CL-915. The order is forced: the first update builds, the second one finishes, and only then
    does the build of the first one fail."""
    world = World()

    def build(release: Path, _uv: str, _held: int) -> None:
        world.fs.unlink(XD / "current")
        world.fs.link(XD / "current", f"releases/{release.name}")
        raise OSError("the build of the first one")

    said: list[str] = []
    assert world.update_new(build=build, out=said.append) != 0
    assert world.pointer() == "v2" and world.fs.exists(XD / "releases/v2/RELEASE")
    assert "v2 is the active release now" in "".join(said)


def test_a_second_update_or_restore_is_refused_while_an_update_runs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CL-927: the second one took over the folder of the first, and the first then removed what had become the active release. During the build nothing marks the update as in
    progress yet; during the migration the advice was to "finish" an update that still ran."""
    world = World()
    refused: list[str] = []
    releases = world.fs.lstat(XD / "releases")
    assert releases is not None

    def others(held: int | None) -> None:
        assert (
            held == releases.inode
        )  # the child gets THIS lock (the fake's descriptor is the inode)
        for args in ([str(world.dl / "crewhub-loops-v2.tar.gz")], ["--latest"], []):
            assert world.update(*args) == service_cmd.EXIT_REFUSED
            refused.append(capsys.readouterr().err)
        assert restore(world, world.dl) == service_cmd.EXIT_REFUSED
        refused.append(capsys.readouterr().err)

    def build(release: Path, uv: str, held: int | None) -> None:
        others(held)
        world.build(release, uv, held)

    def candidate(launcher: Path, rid: str, lock: int, held: int | None) -> int:
        others(held)
        return world.candidate(launcher, rid, lock, held)

    assert world.update_new(build=build, run_candidate=candidate) == 0
    assert len(refused) == 8 and all("another update or restore" in said for said in refused)
    assert world.pointer() == "v2" and world.built("v2") and world.active
    assert world.update() == 0  # and the lock is free again


def test_the_build_and_the_migration_keep_the_lock_of_a_killed_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-927: they still write after the updater is gone, so no other update may start next to them."""
    kept: list[tuple[int, ...]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        kept.append(kw["pass_fds"])  # type: ignore[arg-type]
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(service_cmd.subprocess, "run", run)
    release = service_cmd.service_release
    monkeypatch.setattr(release, "build_venv", lambda _release, *, uv, run: run([uv]))
    monkeypatch.setattr(release, "record_tree_hash", lambda _release: None)
    monkeypatch.setattr(release, "freeze", lambda _release: None)
    for held in (7, None):  # None: a disk that cannot lock a folder
        service_cmd._real_build(HOME, "uv", held)
        service_cmd._real_run_candidate(HOME, NEW_RID, 5, held)
    assert kept == [(7,), (5, 7), (), (5,)]


def test_only_a_disk_without_locks_or_a_status_at_that_moment_lets_the_update_go_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-927: who updates today on a disk that cannot lock a folder still can. And `status`, which holds the lock for an instant to look, refuses nobody."""
    looked = service_fs.LockRefused("status looks")
    for answers, goes_on, sentence in (
        ([OSError(errno.EBADF, "no locks")], True, "`releases` folder cannot be locked"),
        ([looked, service_fs.HeldLock(-1, 0)], True, "crewhub is now release"),
        ([OSError(errno.EIO, "a broken disk")], False, "could not be locked (OSError)"),
        ([service_fs.UnsafePath("a link")], False, "is a link or not a folder"),
    ):
        world, said = World(), []
        monkeypatch.setattr(world.fs, "lock_folder", Mock(side_effect=answers))
        assert (world.update_new(out=said.append) == 0) is goes_on
        assert sentence in "".join(said) + capsys.readouterr().err
        assert world.pointer() == ("v2" if goes_on else "v1") and world.active


def test_a_release_whose_support_files_cannot_be_installed_is_refused_before_anything_stops() -> (
    None
):
    for label, build in (
        (
            "a unit not in the expected form",
            lambda: tarball({"infra/service/crewhub.service": b"[Service]\n"}),
        ),
        (
            "a unit with an unknown placeholder",
            lambda: tarball(
                {"infra/service/crewhub.service": (service_cmd.UNIT_MARK + " x @NOPE@\n").encode()}
            ),
        ),
        ("no launcher", lambda: tarball(drop=("clients/crewhub_launch.py",))),
        ("no unit file", lambda: tarball(drop=("infra/service/crewhub.service",))),
    ):
        world = World(build())
        before = untouched(world)
        assert world.update_new() == 6, label
        assert (
            world.active
            and world.pointer() == "v1"
            and not world.fs.exists(XS / "update/IN-PROGRESS")
        ), label
        assert not world.fs.exists(XD / "releases/v2") and untouched(world) == before, label
        assert not [c for c in world.run.systemctl() if c[:1] == ["stop"]], label


# ================================================================================================================ outside review r2 on #1069: reload, sync
def calls_of(world: World) -> list[str]:
    return [c[0] for c in world.run.systemctl()]


def test_systemd_is_told_to_re_read_before_any_unit_is_started_on_every_road_and_a_failed_reload_starts_nothing() -> (
    None
):
    """Unconditional: even when no unit file differs (a cut update may have replaced one and never told systemd). On the update, on the recovery that finishes forward and on the one
    that goes back. A reload that fails is red and nothing is started; the next run tries again."""
    ok = World()
    assert ok.update_new() == 0
    names = calls_of(ok)
    assert names.index("daemon-reload") < names.index("start")
    forward = World()
    forward.cut = "fsynced"
    with pytest.raises(PowerCut):
        forward.update_new()
    forward.power_cut()
    forward.run.calls.clear()
    assert forward.update() == 0
    names = calls_of(forward)
    assert names.index("daemon-reload") < names.index("start"), "the forward recovery"
    back = World()
    back.cut = "candidate-done"
    with pytest.raises(PowerCut):
        back.update_new()
    back.power_cut()
    back.run.calls.clear()
    assert back.update() == 0
    names = calls_of(back)
    assert names.index("daemon-reload") < names.index("start"), "the recovery that goes back"
    # a failing reload
    bad = World()
    bad.run.when("daemon-reload", code=1)
    assert bad.update_new() == service_cmd.EXIT_RED
    assert "start" not in calls_of(bad) and not bad.active, "nothing was started"
    assert bad.journal()[-1]["phase"] != "done" and bad.pointer() == "v2"
    assert bad.update() == service_cmd.EXIT_RED and "start" not in calls_of(bad), (
        "still red, still nothing"
    )
    bad.run.rules.pop(0)
    assert bad.update() == 0 and bad.active and bad.journal()[-1]["phase"] == "done"


def test_recovery_syncs_every_support_file_it_finds_already_in_place() -> None:
    """A run that was cut after the rename and before the sync (a kill: the page cache keeps the file) leaves the NEW files in place but not durable. 'Already there' is not done: the
    recovery fsyncs each one and its folder, so a power cut after the recovery cannot bring the old files back."""
    world = World()
    world.cut = (
        "committed-journaled"  # the pointer is new and durable; the support step has not run
    )
    with pytest.raises(PowerCut):
        world.update_new()
    world.held.clear()
    world.cut = None
    for (
        src,
        dest,
        _mode,
    ) in (
        service_cmd.BIN_FILES
    ):  # the files the cut run had renamed into place: written, not durable
        world.fs.write_new(XD / "bin" / f".{dest}.n", bin_text("v2", src))
        world.fs.rename(XD / "bin" / f".{dest}.n", XD / "bin" / dest, overwrite=True)
    for unit in service_cmd.UNITS:
        world.fs.write_new(UNITS / f".{unit}.n", unit_text("v2", unit))
        world.fs.rename(UNITS / f".{unit}.n", UNITS / unit, overwrite=True)
    assert world.update() == 0
    world.power_cut()
    assert support_files(world) == expected_support("v2")


def uploads_on_another_disk(world: World) -> None:
    """The person made the uploads folder itself a link: its files are on another disk."""
    world.fs.unlink(XS / "uploads/a.txt")
    world.fs.rmdir(XS / "uploads")
    world.fs.link(XS / "uploads", "/other/disk")
    world.fs.sync_all()


@pytest.mark.parametrize("a_link", [True, False])
def test_a_failed_update_comes_back_when_the_uploads_folder_cannot_be_moved(a_link: bool) -> None:
    """The update did not touch the files, so they stay where they are: only the database is put
    back. Stopping there would leave crewhub down with half a restore."""
    world, said = World(), []
    real = world.fs.rename

    def rename(src: Path, dst: Path, **kw: bool) -> None:
        if src == XS / "uploads":
            raise OSError(16, "in use")  # a folder that is mounted there
        real(src, dst, **kw)

    def fails(launcher: Path, rid: str, lock: int, held: int | None) -> int:
        world.candidate(launcher, rid, lock, held)  # the database is changed
        if a_link:
            uploads_on_another_disk(world)
        else:
            world.fs.rename = rename  # type: ignore[method-assign]
        return 1

    assert world.update_new(run_candidate=fails, out=said.append) == 6
    assert world.pointer() == "v1" and world.active and world.database()["rows"] == ["old"]
    assert world.fs.readlink(XS / "uploads") == ("/other/disk" if a_link else None)
    assert a_link or world.fs.listdir(XS / "uploads") == ["a.txt"]
    assert not world.fs.exists(XS / "update/IN-PROGRESS")
    assert any("uploaded files were not touched" in line for line in said)


def test_a_restore_refuses_a_linked_uploads_folder_first_and_its_way_works(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = World()
    archive = XS / "backup" / world.snapshot(None, "v1", "a" * 40, IID)[0]
    folder = snapshot_folder(world)
    uploads_on_another_disk(world)
    before = untouched(world)
    assert restore(world, archive) == 6 and untouched(world) == before
    assert f"\n    unlink {XS / 'uploads'}\n" in capsys.readouterr().err
    assert restore(world, folder) == 0  # a database alone does not touch the files
    assert world.database()["rows"] == ["snap"]
    assert world.fs.readlink(XS / "uploads") == "/other/disk"
    world.fs.unlink(XS / "uploads")  # what the message says
    assert restore(world, archive) == 0 and world.database()["rows"] == ["old"]
    assert world.fs.listdir(XS / "uploads") == ["a.txt"]


@pytest.mark.parametrize("code", [0, errno.EBUSY, errno.EXDEV])
def test_an_uploads_folder_with_a_device_of_its_own_is_moved_when_it_can_be(
    code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    """A btrfs subvolume has another device number and can be moved (0). A disk that is mounted there
    cannot: only then the message says what such a disk needs."""
    world = World()
    archive = XS / "backup" / world.snapshot(None, "v1", "a" * 40, IID)[0]
    world.fs._node(XS / "uploads").dev = 99
    world.fs.put(XS / "state/crewhub.db", json.dumps({"v": 3, "rows": ["now"], "audit": []}))
    world.fs.put(XS / "uploads/later.txt", "newer")
    world.fs.sync_all()
    real = world.fs.rename

    def rename(src: Path, dst: Path, **kw: bool) -> None:
        if code and src == XS / "uploads":
            raise OSError(code, "mounted")
        real(src, dst, **kw)

    world.fs.rename = rename  # type: ignore[method-assign]
    if code:
        assert restore(world, archive) == 6
        said = capsys.readouterr().err
        assert f"\n    sudo umount {XS / 'uploads'}\n" in said and "nothing was changed" in said
        assert world.database()["rows"] == ["now"]
        assert world.fs.listdir(XS / "uploads") == ["a.txt", "later.txt"]
        world.fs.rename = real  # type: ignore[method-assign]
    assert restore(world, archive, now=lambda: 1_700_000_100.0) == 0
    assert world.database()["rows"] == ["old"] and world.fs.listdir(XS / "uploads") == ["a.txt"]
    assert "umount" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "which", [XS / "uploads", XS / "uploads.restoring", XS / "state/crewhub.db"]
)
def test_a_restore_that_cannot_move_something_puts_everything_back(
    which: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A folder that is not yours, a place in use: whatever it is, never the new database beside
    the old files."""
    world = World()
    archive = XS / "backup" / world.snapshot(None, "v1", "a" * 40, IID)[0]
    world.fs.put(XS / "state/crewhub.db", json.dumps({"v": 3, "rows": ["now"], "audit": []}))
    world.fs.put(XS / "state/crewhub.db-wal", "last work")
    world.fs.put(XS / "uploads/later.txt", "newer")
    world.fs.sync_all()
    real = world.fs.rename

    def rename(src: Path, dst: Path, **kw: bool) -> None:
        if src == which:
            raise PermissionError(13, "not yours")
        real(src, dst, **kw)

    live = {k: v for k, v in untouched(world).items() if k.startswith(("xs/state", "xs/uploads/"))}
    world.fs.rename = rename  # type: ignore[method-assign]
    assert restore(world, archive) == 6
    after = untouched(world)
    assert "umount" not in capsys.readouterr().err
    assert {k: after.get(k) for k in live} == live
    world.fs.rename = real  # type: ignore[method-assign]
    later = 1_700_000_100.0
    assert restore(world, archive, now=lambda: later) == 0 and world.database()["rows"] == ["old"]
    assert world.fs.listdir(XS / "uploads") == ["a.txt"]


@pytest.mark.parametrize("cut", ["", "rollback-fsynced", "restore-db-placed"])
def test_going_back_to_the_version_before_that_cannot_move_something_changes_nothing(
    cut: str,
) -> None:
    """Also when it finishes one that was cut off: it stands where that one left it."""
    world = World()
    assert world.update_new() == 0
    archive = next(n for n in world.fs.listdir(XS / "backup") if n.startswith("crewhub-backup-"))
    if cut:
        world.cut = cut
        with pytest.raises(PowerCut):
            restore(world, XS / "backup" / archive)
        world.power_cut()
    before = world.pointer(), world.database(), world.manifest()
    assert before[0] == ("v1" if cut else "v2")
    real = world.fs.rename

    def rename(src: Path, dst: Path, **kw: bool) -> None:
        if src == XS / "uploads":
            raise OSError(16, "in use")
        real(src, dst, **kw)

    world.fs.rename = rename  # type: ignore[method-assign]
    assert restore(world, XS / "backup" / archive, now=lambda: 1_700_000_050.0) == 6
    assert (world.pointer(), world.database(), world.manifest()) == before
    world.fs.rename = real  # type: ignore[method-assign]
    assert restore(world, XS / "backup" / archive, now=lambda: 1_700_000_100.0) == 0
    assert world.pointer() == "v1" and world.database()["rows"] == ["old"]


def test_a_disk_mounted_at_the_uploads_folder_is_refused_before_anything_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every try would leave a whole copy on the first disk otherwise."""
    world, table = World(), tmp_path / "mountinfo"
    archive = XS / "backup" / world.snapshot(None, "v1", "a" * 40, IID)[0]
    world.fs.sync_all()
    line = "36 35 98:0 / {} rw,noatime shared:1 - ext4 /dev/sdb1 rw\n"
    table.write_text(line.format("/") + line.format(XS / "uploads"))
    monkeypatch.setattr(service_update.service_restore, "MOUNTS", table)
    before, folders = untouched(world), world.fs.listdir(XS / "backup")
    for _ in range(2):
        assert restore(world, archive, typed=lambda _q: pytest.fail("asked")) == 6
        assert f"\n    sudo umount {XS / 'uploads'}\n" in capsys.readouterr().err
    assert untouched(world) == before and world.fs.listdir(XS / "backup") == folders
    table.write_text(line.format("/"))
    assert restore(world, archive) == 0


def test_the_list_of_mounts_is_read_as_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mounted, table = service_update.service_restore.mounted_at, tmp_path / "mountinfo"
    place = tmp_path / "my data" / "uploads"
    place.mkdir(parents=True)
    monkeypatch.setattr(service_update.service_restore, "MOUNTS", table)
    assert not mounted(place)  # no such list, as on a Mac: then the move is tried
    escaped = str(place).replace(" ", "\\040")
    table.write_text(f"36 35 98:0 / {escaped} rw - ext4 /dev/sdb1 rw\n")
    assert mounted(place) and not mounted(place.parent)
    (tmp_path / "home").symlink_to(tmp_path / "my data")
    assert mounted(tmp_path / "home" / "uploads")  # the list has the real place
    table.write_text(f"36 35 98:0 / {escaped}/inside rw - ext4 /dev/sdb1 rw\n\nhalf a line\n")
    assert not mounted(place)


@pytest.mark.parametrize("code", [errno.EBUSY, errno.EACCES])
@pytest.mark.parametrize("older", [False, True])
def test_a_restore_that_is_refused_at_the_move_clears_only_what_it_made_itself(
    older: bool, code: int
) -> None:
    """Without a list of mounts (a Mac) the copy is made before the refusal. What a run that was cut
    off left there earlier is not of this run: that is kept."""
    world = World()
    archive = XS / "backup" / world.snapshot(None, "v1", "a" * 40, IID)[0]
    if older:
        world.fs.put(XS / "state/crewhub.db.restoring", "of an earlier run")
        world.fs.put(XS / "uploads.restoring/kept.txt", "of an earlier run")
    world.fs.sync_all()
    before = set(world.fs.listdir(XS / "backup"))
    real = world.fs.rename

    def rename(src: Path, dst: Path, **kw: bool) -> None:
        if src == XS / "uploads":
            raise OSError(code, "no")
        real(src, dst, **kw)

    world.fs.rename = rename  # type: ignore[method-assign]
    for turn in range(3):
        assert restore(world, archive, now=lambda n=turn: 1_700_000_100.0 + n) == 6
    names = world.fs.listdir(XS) + world.fs.listdir(XS / "state")
    assert not [n for n in names if n.endswith(".restoring")]
    new = sorted(set(world.fs.listdir(XS / "backup")) - before)
    assert len(new) == (1 if older else 0)
    for folder in new:
        assert sorted(world.fs.listdir(XS / "backup" / folder)) == [
            "RESTORED-FROM",
            "stale-crewhub.db.restoring",
            "stale-uploads.restoring",
        ]
    world.fs.rename = real  # type: ignore[method-assign]
    assert restore(world, archive, now=lambda: 1_700_000_200.0) == 0
