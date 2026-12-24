"""CL-548 (in memory): `crewhub service uninstall [--purge-data]` deletes EXACTLY the plan it printed, each entry re-checked right before it goes, and nothing else.

The filesystem is `FakeFs`, systemctl is a recorder, the terminal is two fakes: nothing here touches a disk, a process or a real HOME. Each refusal and each "left in place" below is a case the
three outside review verdicts on #1057 found: a file added while the prompt waits, an operator's file in uploads, an unrelated adopt.log, a symlinked state folder, a dangling link that was there before, a run
without a terminal, a tampered inventory. The real proof on a real HOME is a lab task written in the PR."""

import hashlib
import json
import os
from pathlib import Path

import pytest
import service_remove  # noqa: E402  (loaded by test_service_commands' sys.path)

from crewhub_loops.domain import intake_mark
from fake_service_fs import FakeFs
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
IID = "0123456789abcdef0123"
TAG = "v1"
MARK = "# crewhub-service: test\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class World:
    """An installed service in memory: the files, the release with its environment, the state folder, and the inventory that names exactly what the install made."""

    def __init__(self) -> None:
        self.fs = FakeFs()
        self.run = Recorder()
        self.out: list[str] = []
        self.tty = True
        self.answer = IID
        self.during_prompt = lambda: None
        self.files: list[Path] = []
        self.key_record: (
            list[tuple[str, str, str]] | None
        ) = []  # CL-762: the rows of service_key_files the purge reads (none: no key of the service is recorded)
        self.record_read: list[
            tuple[list[list[str]], int]
        ] = []  # CL-762: when it was read: the systemctl calls made so far, how many locks this run holds
        fs = self.fs
        for name in service_cmd.UNITS:
            self.put(UNITS / name, MARK + name + "\n", track=True)
        self.put(XD / "bin/crewhub-launch", "#!launch\n", mode=0o755, track=True)
        self.put(HOME / ".local/bin/crewhub", "#!wrapper\n", mode=0o755, track=True)
        self.put(XC / "secrets/plugin-secrets.key", "k" * 32, mode=0o400, track=True)
        rel = XD / "releases" / TAG
        self.put(rel / "RELEASE", f"version={TAG}\n")
        self.put(rel / "services/api/uv.lock", "lock\n")
        self.put(rel / "clients/tool.py", "print(1)\n", mode=0o555)
        self.put(rel / ".venv/bin/python", "#!py\n", mode=0o755)
        self.put(rel / ".venv/lib/site.py", "x = 1\n")
        fs.mkdirs(rel / ".venv/empty")
        fs.link(rel / ".venv/bin/python3", "python")
        fs.link(XD / "current", f"releases/{TAG}")
        self.put(XS / "state/crewhub.db", "db")
        self.put(XS / "state/.owner.lock", "")
        self.put(XS / "state/.owner-lock-v1", "1\n")
        self.put(XS / "uploads/precious.txt", "an operator's file")
        self.put(XS / "adopt.log", "an unrelated log")
        self.put(XC / "host.toml", "host")
        for folder in (
            XD,
            XD / "bin",
            XD / "releases",
            XC,
            XC / "secrets",
            XS,
            XS / "state",
            XS / "uploads",
            XS / "backup",
            XS / "run",
            UNITS,
            HOME / ".local/bin",
        ):
            fs.mkdirs(folder)
        self.seal()

    def put(self, path: Path, data: str, mode: int = 0o644, track: bool = False) -> None:
        self.fs.put(path, data)
        self.fs._node(path).mode = mode
        if track:
            self.files.append(path)

    def seal(self) -> None:
        """Write the release's two hashes and the inventory with the manifest, as the install does."""
        rel = XD / "releases" / TAG
        for name in (".tree-sha256", ".venv-ok"):
            if self.fs.exists(rel / name):
                self.fs.unlink(rel / name)
        nodes = service_remove.walk_release(self.fs, rel)
        tree, venv = service_remove.release_digests(nodes)
        self.put(rel / ".tree-sha256", tree + "\n")
        self.put(rel / ".venv-ok", json.dumps({"tree_sha256": tree, "venv_sha256": venv}))
        self.inv = {
            "v": 1, "install_id": IID, "dirs": [str(p) for p in (XD, XD / "bin", XD / "releases", XC, XC / "secrets", XS, XS / "state", XS / "uploads", XS / "backup", XS / "run")],
            "releases": {TAG: tree}, "venvs": {TAG: venv}, "marker": str(XS / "state/.owner-lock-v1"),
            "data": ["state/crewhub.db", "state/crewhub.db-wal", "state/crewhub.db-shm"],
            "files": [{"path": str(p), "sha256": sha(self.fs.read_bytes(p))} for p in self.files],
        }  # fmt: skip
        self.write_identity()

    def write_identity(self) -> None:
        for name in ("install-inventory.json", "service.json"):
            if self.fs.exists(XC / name):
                self.fs.unlink(XC / name)
        raw = json.dumps(self.inv, indent=1).encode()
        self.put(XC / "install-inventory.json", raw.decode(), mode=0o600)
        self.put(
            XC / "service.json",
            json.dumps({"v": 1, "install_id": IID, "inventory_sha256": sha(raw)}),
            mode=0o600,
        )

    def deps(self):  # noqa: ANN201
        def typed(_question: str) -> str:
            self.during_prompt()
            return self.answer

        world = self

        class RecordDb:  # CL-762: the database's record of the service's own key files, as `RealDb.service_key_files` gives it
            def service_key_files(self, path: Path) -> list[tuple[str, str, str]] | None:
                assert (
                    path == XS / "state/crewhub.db"
                )  # read from the database this purge removes, nothing else
                world.record_read.append((world.run.systemctl(), len(world.fs.locks)))
                return world.key_record

        return service_cmd.Deps(
            home=HOME,
            run=self.run,
            fs=self.fs,
            db=RecordDb(),
            uid=os.getuid,
            platform="linux",
            is_wsl=False,
            out=self.out.append,
            isatty=lambda: self.tty,
            typed=typed,
        )

    def uninstall(self, *flags: str) -> int:
        return service_cmd.main(["service", "uninstall", *flags], self.deps())

    def text(self) -> str:
        return "\n".join(self.out)

    def left(self, path: Path) -> bool:
        return self.fs.exists(path)


def test_a_dry_run_and_a_run_without_a_terminal_delete_nothing_and_print_the_plan() -> None:
    w = World()
    w.tty = False
    assert w.uninstall() == 0 and w.fs.removed == [] and w.run.systemctl() == []
    text = w.text()
    assert (
        "UNINSTALL plan" in text
        and "DRY RUN" in text
        and f"release {XD / 'releases' / TAG}" in text
        and str(UNITS / "crewhub.service") in text
    )
    assert (
        "stays:" in text and str(XC / "secrets/plugin-secrets.key") in text
    )  # the key the install made stays unless --purge-data
    # a terminal but the wrong id typed: refused, nothing stopped or removed
    w.tty, w.answer = True, "wrong"
    assert w.uninstall() == 6 and w.fs.removed == [] and w.run.systemctl() == []
    # the same with a terminal and a non-matching prefix of the id
    w.answer = IID[:-1]
    assert w.uninstall() == 6 and w.fs.removed == []


def test_uninstall_deletes_exactly_the_plan_keeps_the_data_and_everything_it_did_not_make() -> None:
    w = World()
    assert w.uninstall() == 0
    for gone in (
        UNITS / "crewhub.service",
        XD / "bin/crewhub-launch",
        HOME / ".local/bin/crewhub",
        XD / "current",
        XD / "releases",
        XD / "bin",
        XD,
    ):
        assert not w.left(gone), gone
    for kept in (
        XS / "state/crewhub.db",
        XS / "state/.owner.lock",
        XS / "uploads/precious.txt",
        XS / "adopt.log",
        XC / "host.toml",
        XC / "service.json",
        XC / "install-inventory.json",
        XC / "secrets/plugin-secrets.key",
    ):
        assert w.left(kept), kept
    # the units were disabled and stopped first (only the ones this install wrote), the owner lock was taken, systemd reloaded
    assert w.run.systemctl()[0][:2] == ["disable", "--now"] and w.run.systemctl()[-1] == [
        "daemon-reload"
    ]
    assert set(w.run.systemctl()[0][2:]) == set(service_cmd.ENABLE)
    assert "The data is kept" in w.text()


def test_purge_deletes_only_what_the_inventory_names_and_names_what_it_leaves() -> None:
    w = World()
    assert w.uninstall("--purge-data") == 0
    for gone in (
        XS / "state/crewhub.db",
        XS / "state/.owner-lock-v1",
        XS / "state/.owner.lock",
        XC / "secrets",
        XC / "service.json",
        XC / "install-inventory.json",
        XD,
    ):
        assert not w.left(gone), gone
    # CL-962: uploaded files stay, so one empty file says that the database went on purpose
    assert w.fs.names(XS / "state") == ["removed-on-purpose"]
    assert f"left in place: {XS / 'state/removed-on-purpose'}" in w.text()
    # an operator's file in uploads, an adopt.log nobody recorded, the host's own settings: left in place, and named
    for kept in (XS / "uploads/precious.txt", XS / "adopt.log", XC / "host.toml"):
        assert w.left(kept), kept
    text = w.text()
    assert "host.toml" in text and "left in place" in text
    # The coordinator: under the exact heading, one path each, in the plan AND after the delete
    assert text.count("your data is NOT gone:") == 2
    after = text.split("your data is NOT gone:")[-1]
    assert f"  {XS / 'adopt.log'}\n" in after + "\n" and str(XS / "uploads") in after
    assert "your data is NOT gone:" not in World().text()  # (a fresh world has printed nothing)
    assert (
        w.left(XS) and w.left(XC) and w.left(XS / "uploads")
    )  # a folder with something unlisted in it is never removed


def test_purge_takes_every_database_file_only_from_a_state_folder_the_install_made() -> None:
    """The inventory of `World` names crewhub.db alone, as every install before this does."""
    small = [
        XS / "state" / f"{name}{tail}"
        for name in service_remove.DATABASES[1:]
        for tail in ("", "-wal", "-shm")
    ] + [XS / "state" / intake_mark.NAME]
    strange = XS / "state/write-boundary.db.mine"  # not one of the names: never taken

    def world() -> World:
        w = World()
        for path in (*small, strange):
            w.put(path, "x")
        return w

    w = world()
    assert w.uninstall("--purge-data") == 0
    assert not any(w.left(p) for p in small) and w.left(strange) and str(strange) in w.text()
    kept = world()  # without --purge-data the data stays
    assert kept.uninstall() == 0 and all(kept.left(p) for p in small)
    for key, value in (("dirs", str(XS / "state")), ("data", "state/crewhub.db")):
        w = world()  # a folder it did not make, or a database it did not name
        w.inv[key].remove(value)
        w.write_identity()
        assert w.uninstall("--purge-data") == 0 and all(w.left(p) for p in small), key


def test_a_file_that_appears_or_changes_after_the_plan_is_left_and_named_never_deleted() -> None:
    w = World()
    rel = XD / "releases" / TAG

    def meanwhile() -> None:  # while the confirm prompt waits
        w.put(rel / "precious.txt", "added during the prompt")
        w.put(rel / "clients/also.txt", "added in a subfolder")
        w.put(XD / "bin/mine", "an operator's launcher")
        w.fs._node(UNITS / "crewhub.service").live = (MARK + "edited by the owner\n").encode()

    w.during_prompt = meanwhile
    lay = service_cmd.Layout(HOME)
    manifest, inv, _ = service_remove.load(service_cmd, w.deps(), lay)
    planned_before = {
        str(i.path)
        for i in service_remove.build_plan(service_cmd, w.deps(), lay, manifest, inv, True).items
    }
    assert w.uninstall("--purge-data") == 0
    assert (
        w.left(rel / "precious.txt")
        and w.left(rel / "clients/also.txt")
        and w.left(XD / "bin/mine")
    )
    assert w.left(
        UNITS / "crewhub.service"
    )  # changed since the plan: its hash is not the recorded one
    assert not w.left(rel / "RELEASE") and not w.left(
        rel / ".venv/bin/python"
    )  # the rest of the plan went
    assert (
        w.left(rel) and w.left(rel / "clients") and w.left(XD / "releases") and w.left(XD)
    )  # the folders that hold something unlisted stay
    text = w.text()
    for name in ("precious.txt", "also.txt", "mine", "crewhub.service"):
        assert name in text, name
    # nothing outside the plan was ever deleted: every path the filesystem removed is an entry of the plan made BEFORE the prompt
    assert (
        set(w.fs.removed) <= planned_before
        and str(rel / "precious.txt") not in w.fs.removed
        and str(XD / "bin/mine") not in w.fs.removed
    )


def test_a_release_that_is_not_what_was_staged_is_left_whole_and_a_replaced_entry_is_not_deleted() -> (
    None
):
    w = World()
    rel = XD / "releases" / TAG
    w.put(rel / "extra.py", "added before the plan")  # not in the tree hash the inventory recorded
    assert w.uninstall() == 0
    assert (
        w.left(rel / "RELEASE") and w.left(rel) and "its files are not what was staged" in w.text()
    )
    # a file replaced by another with the same name (new inode) between the plan and the delete
    w = World()
    path = XD / "bin/crewhub-launch"

    def swap() -> None:
        w.fs.unlink(path)
        w.put(path, "#!launch\n", mode=0o755)  # same bytes, another file

    w.during_prompt = swap
    assert w.uninstall() == 0
    assert w.left(path) and "it changed since the plan" in w.text()


def test_an_environment_or_a_unit_that_is_not_what_the_install_made_is_left_before_anything_is_planned_for_it() -> (
    None
):
    w = World()
    rel = XD / "releases" / TAG
    w.put(
        rel / ".venv/lib/injected.py", "evil = 1\n"
    )  # inside the environment: the tree hash does not see it, the environment hash does
    w.fs._node(UNITS / "crewhub-backup.service").live = (
        MARK + "edited\n"
    ).encode()  # edited before the plan
    assert w.uninstall("--purge-data") == 0
    assert (
        w.left(rel / ".venv/lib/injected.py")
        and w.left(rel / "RELEASE")
        and "its environment is not what was made for it" in w.text()
    )
    assert w.left(UNITS / "crewhub-backup.service") and "not the file this install made" in w.text()
    assert not w.left(UNITS / "crewhub.service")


def test_a_link_in_the_way_a_dangling_link_that_was_there_and_a_missing_proof_refuse_or_are_never_touched() -> (
    None
):
    # the state folder replaced by a link: the lock cannot be reached without following it, so nothing is removed
    w = World()
    state = w.fs._walk(XS)
    assert state is not None
    del state.entries["state"]
    state.entries["state"] = type(state)("link", "/elsewhere")
    assert w.uninstall() == 6 and w.fs.removed == []
    # the releases folder replaced by a link: the plan refuses before anything is walked
    w = World()
    xd = w.fs._walk(XD)
    assert xd is not None
    del xd.entries["releases"]
    xd.entries["releases"] = type(xd)("link", "/elsewhere")
    assert w.uninstall() == 6 and w.fs.removed == [] and w.run.systemctl() == []
    # a dangling link that was there before, where the inventory names a key: it is not that file, so it stays; so does a pointer that is not ours
    w = World()
    key = XC / "secrets/plugin-secrets.key"
    w.fs.unlink(key)
    w.fs.link(key, "/nowhere")
    w.fs.unlink(XD / "current")
    w.fs.link(XD / "current", "/somewhere/else")
    assert w.uninstall("--purge-data") == 0
    assert w.fs.target(key) == "/nowhere" and w.fs.target(XD / "current") == "/somewhere/else"
    assert str(key) not in w.fs.removed and str(XD / "current") not in w.fs.removed
    # the owner lock held by a server, or missing: no proof, nothing removed (the units were already stopped, and the sentence says so)
    for label in ("held", "missing"):
        w = World()
        if label == "held":
            w.fs.held.add(str(XS / "state/.owner.lock"))
        else:
            w.fs.unlink(XS / "state/.owner.lock")
        assert w.uninstall() == 6 and w.fs.removed == [], label
    # systemctl cannot stop the units: nothing removed, no lock taken
    w = World()
    w.run.when("disable", "--now", *[u for u in service_cmd.ENABLE], code=1)
    w.run.when_has("disable", code=1)
    assert w.uninstall() == 6 and w.fs.removed == []


def test_a_tampered_missing_or_foreign_inventory_refuses_before_anything_is_deleted() -> None:
    for label in ("changed", "missing", "other-id", "outside", "unclean", "mode"):
        w = World()
        inv = XC / "install-inventory.json"
        if label == "changed":
            w.fs._node(inv).live += b" "
        elif label == "missing":
            w.fs.unlink(inv)
        elif label == "other-id":
            w.inv["install_id"] = "ffffffffffffffffffff"
            w.write_identity()
            manifest = json.loads(w.fs.read_bytes(XC / "service.json"))
            manifest["install_id"] = IID
            w.fs._node(XC / "service.json").live = json.dumps(manifest).encode()
        elif (
            label == "outside"
        ):  # an inventory that names a file outside the install's own folders, sealed properly
            w.inv["files"].append({"path": str(HOME / ".ssh/id_ed25519"), "sha256": "0" * 64})
            w.write_identity()
        elif label == "unclean":
            w.inv["files"].append({"path": str(XD / "bin/../../x"), "sha256": "0" * 64})
            w.write_identity()
        else:
            w.fs._node(inv).mode = 0o644
        assert (
            w.uninstall("--purge-data") == 6 and w.fs.removed == [] and w.run.systemctl() == []
        ), label
    # nothing installed at all: nothing to remove
    empty = World.__new__(World)
    empty.fs, empty.run, empty.out, empty.tty, empty.answer, empty.during_prompt = (
        FakeFs(),
        Recorder(),
        [],
        True,
        IID,
        lambda: None,
    )
    assert empty.uninstall() == 0 and "nothing to remove" in empty.text()


def test_the_release_and_environment_hashes_are_the_formulas_the_install_records() -> None:
    """The tree and environment hashes are recomputed from a walk; here they are written out by hand, row by row, exactly as `service_release.tree_hash` and `venv_hash` build them
    (a path, the executable bit, the sha256; a link by its target), so a drift of either side fails."""
    w = World()
    rel = XD / "releases" / TAG
    nodes = service_remove.walk_release(w.fs, rel)

    def row(path: str, data: str, exe: bool) -> str:
        return f"{path}\0{exe}\0{sha(data.encode())}\n"

    tree = hashlib.sha256(
        (
            row("RELEASE", f"version={TAG}\n", False)
            + row("clients/tool.py", "print(1)\n", True)
            + row("services/api/uv.lock", "lock\n", False)
        ).encode()
    ).hexdigest()
    venv = hashlib.sha256(
        (
            row("bin/python", "#!py\n", True)
            + "bin/python3\0link\0python\n"
            + row("lib/site.py", "x = 1\n", False)
        ).encode()
    ).hexdigest()
    assert service_remove.release_digests(nodes) == (tree, venv)
    assert {n.rel for n in nodes if n.kind == "dir"} >= {
        "clients",
        ".venv/bin",
        ".venv/lib",
        ".venv/empty",
        ".venv",
    }
    assert (
        "outside the boundary" in service_remove.__doc__ and "same user" in service_remove.__doc__
    )  # the threat model, in one place


def test_the_database_has_a_digest_in_the_plan_and_a_database_that_changes_before_its_delete_is_left_and_named() -> (
    None
):
    w = World()
    lay = service_cmd.Layout(HOME)
    manifest, inv, _ = service_remove.load(service_cmd, w.deps(), lay)
    db = XS / "state/crewhub.db"
    planned = {
        i.path: i
        for i in service_remove.build_plan(service_cmd, w.deps(), lay, manifest, inv, True).items
    }
    assert (
        planned[db].digest == sha(b"db") and planned[db].label == "data"
    )  # a sha256 at the plan, like every file
    # the service still wrote while the prompt waited: it is stopped and the lock is held before the digest is taken again, so the quiet database is what is checked and deleted
    w.during_prompt = lambda: setattr(
        w.fs._node(db), "live", b"db, written while the prompt waited"
    )
    assert w.uninstall("--purge-data") == 0 and not w.left(db)
    # but a change AFTER that (a racing writer) is caught by the check right before the delete: the database stays, and is named under the heading
    w = World()
    w.fs.hooks[str(db)] = lambda: setattr(w.fs._node(db), "live", b"changed at the last moment")
    assert w.uninstall("--purge-data") == 0 and w.left(db)
    text = w.text()
    assert "only PARTLY removed" in text and f"{db} (it changed since the plan" in text
    assert f"  {db}" in text.split("your data is NOT gone:")[-1]
    # the same for a database file replaced by another (another inode)
    w = World()

    def swap() -> None:
        w.fs.unlink(db)
        w.put(db, "db")

    w.fs.hooks[str(db)] = swap
    assert w.uninstall("--purge-data") == 0 and w.left(db)


def test_the_lock_taken_must_be_the_file_the_plan_recorded_and_stays_held_until_the_last_delete(
    capsys: pytest.CaptureFixture[str],
) -> None:
    w = World()
    lock = XS / "state/.owner.lock"

    def replace() -> (
        None
    ):  # another file under the same name (another inode) while the prompt waits
        w.fs.unlink(lock)
        w.put(lock, "")

    w.during_prompt = replace
    assert (
        w.uninstall() == 6
        and w.fs.removed == []
        and "not the one the plan recorded" in capsys.readouterr().err
    )
    # the proof is the lock on the recorded file: held (registered) for EVERY delete, and released only after the last one
    w = World()
    assert w.uninstall("--purge-data") == 0
    assert w.fs.removes_with_lock and all(w.fs.removes_with_lock) and w.fs.locks == set()
    # a lock file with a second hard link is no proof either
    w = World()
    w.fs._node(lock).nlink = 2
    assert w.uninstall() == 6 and w.fs.removed == []
    # a lock that a server holds, registered by inode
    w = World()
    w.fs.locks.add(w.fs._node(lock).inode)
    assert w.uninstall() == 6 and w.fs.removed == []


def test_a_hard_linked_file_is_left_at_the_plan_and_at_the_delete_but_a_releases_files_are_not_refused() -> (
    None
):
    w = World()
    w.fs._node(
        XD / "bin/crewhub-launch"
    ).nlink = 2  # a second name for the same file, before the plan
    w.fs._node(XS / "state/crewhub.db").nlink = 2
    w.fs._node(XC / "secrets/plugin-secrets.key").nlink = 2
    rel = XD / "releases" / TAG
    w.fs._node(
        rel / "RELEASE"
    ).nlink = 3  # uv hard-links the venv and the release files from its cache: a hash-checked tree is exempt
    assert w.uninstall("--purge-data") == 0
    for kept in (
        XD / "bin/crewhub-launch",
        XS / "state/crewhub.db",
        XC / "secrets/plugin-secrets.key",
    ):
        assert w.left(kept), kept
    assert "more than one hard link" in w.text() and not w.left(rel)
    # and at the delete: a second link made while the prompt waited
    w = World()
    w.during_prompt = lambda: setattr(w.fs._node(UNITS / "crewhub.service"), "nlink", 2)
    assert w.uninstall() == 0 and w.left(UNITS / "crewhub.service") and "hard link" in w.text()


def test_the_result_lists_what_was_removed_and_every_path_left_found_by_listing_the_data_folder() -> (
    None
):
    w = World()
    # a data folder the install did NOT make (an adopted one): nothing of it is in the inventory's folders, and still every path in it is named
    w.inv["dirs"] = [d for d in w.inv["dirs"] if not d.startswith(str(XS))]
    w.inv["data"] = []
    w.put(XS / "backup/state-2026-daily/crewhub.db", "backup")
    w.put(XS / "update/journal.json", "{}")
    w.write_identity()
    assert w.uninstall("--purge-data") == 0
    text = w.text()
    assert (
        "removed:" in text
        and str(UNITS / "crewhub.service") in text
        and "entries of the release folders" in text
    )
    after = text.split("your data is NOT gone:")[-1]
    for path in (XS / "uploads", XS / "backup", XS / "update", XS / "adopt.log", XS / "state"):
        assert str(path) in after, path
    assert w.left(XS / "backup/state-2026-daily/crewhub.db") and w.left(XS / "update/journal.json")
    # a run that left nothing says so plainly, and a run that left something is never "removed" without the word PARTLY
    w = World()
    w.fs._node(UNITS / "crewhub.service").nlink = 2
    w.uninstall()
    assert (
        "crewhub is removed" in w.text()
    )  # nothing it was asked to delete is left (the linked unit is a plan-time stay)
    w = World()
    w.during_prompt = lambda: w.put(XD / "bin/mine", "an operator's launcher")
    w.uninstall()
    assert "only PARTLY removed" in w.text() and "crewhub is removed" not in w.text()
