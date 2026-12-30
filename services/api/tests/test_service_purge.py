"""CL-568 (in memory): `crewhub service purge-my-data` LISTS the person's data (uploads, backups, adopt.log, the database) with sizes (P1) and, at a terminal after
its own two typed answers, stops the service and deletes exactly that list plus the keys the service's own record names for this install (P2).

The filesystem is the CL-548 `FakeFs` (through `test_service_remove.World`, an installed service in memory), systemctl a recorder, the terminal a fake, the open-file
scan and Docker fakes: nothing here touches a disk, a process or a real HOME. The P2 rows are the design note's section 11, folded where one run proves two points."""

import dataclasses
import hashlib
import os
from pathlib import Path

import pytest
import service_fs  # noqa: E402  (loaded by test_service_commands' sys.path)
import service_purge  # noqa: E402

from crewhub_loops.domain import intake_mark
from fake_service_fs import Node
from test_service_commands import Recorder, fake_tools  # noqa: F401  (an autouse fixture)
from test_service_remove import HOME, IID, UNITS, XC, XS, World, service_cmd

WORD = "DELETE MY DATA"


def purge(w: World, *flags: str) -> int:
    """The list only: no terminal, and a prompt fails the test."""

    def no_prompt() -> None:
        raise AssertionError("purge-my-data asked a question without a terminal")

    w.tty = False
    w.during_prompt = no_prompt
    return service_cmd.main(["service", "purge-my-data", *flags], w.deps())


def delete(
    w: World,
    *answers: str,
    holders: list[int] | None = None,
    docker: str | None = None,
    during_read=None,  # noqa: ANN001
) -> tuple[int, list[str]]:
    """A run at a terminal with these typed answers (the id and the word by default). `w.during_prompt` runs at the second question: after the plan, before the stop."""
    asked: list[str] = []
    answers = answers or (IID, WORD)
    w.tty = True
    deps = w.deps()

    def typed(question: str) -> str:
        asked.append(question)
        if len(asked) == 2:
            w.during_prompt()
        return answers[len(asked) - 1]

    deps.typed = typed
    deps.proc_holders = lambda _paths: list(holders or [])
    deps.which = lambda name: docker if name == "docker" else None
    if during_read is not None:  # something happens WHILE the key record is read
        record = deps.db

        class Swapping:
            def service_key_files(self, path: Path):  # noqa: ANN202
                rows = record.service_key_files(path)
                during_read()
                return rows

        deps.db = Swapping()
    return service_cmd.main(["service", "purge-my-data"], deps), asked


def clock(w: World) -> dict[int, int]:
    """The fake filesystem with modification times: `lstat` reports mtimes[inode] (0 until a test writes one), as RealFs.lstat reports st_mtime_ns."""
    mtimes: dict[int, int] = {}
    plain = w.fs.lstat

    def lstat(path: Path) -> service_fs.Stat | None:
        st = plain(path)
        return None if st is None else dataclasses.replace(st, mtime_ns=mtimes.get(st.inode, 0))

    w.fs.lstat = lstat  # type: ignore[method-assign]
    return mtimes


def sha(data: str) -> str:
    return hashlib.sha256(data.encode()).hexdigest()


def data_world() -> World:
    w = World()
    for i in range(15):
        w.put(XS / f"uploads/t/{i:02d}.png", "p" * (1000 + i))
    w.put(XS / "backup/state-20261204-030000-daily/crewhub.db", "b" * 2_000_000)
    w.put(XS / "backup/state-20261204-030000-daily/SHA256SUMS", "sums")
    w.put(XS / "state/write-boundary.db", "wb")
    w.put(XS / "state/crewhub.db-wal", "wal")
    w.put(XC / "secrets/host-x.key", "never printed")
    return w


def test_every_database_file_the_server_makes_is_known_to_the_removal() -> None:
    """The list of the other database files is complete by its own check, so a new file there is red here."""
    root = Path(service_purge.__file__).resolve().parents[1]
    listed = (root / "scripts/write-other-databases.txt").read_text(encoding="utf-8").splitlines()
    others = {line.split("|")[-1].strip() for line in listed if "|" in line}
    assert others and others | {"crewhub.db"} == set(service_purge.DATABASES)
    for name in service_purge.DATABASES:  # each one is really deleted, its log and index first
        w = World()
        for tail in ("", "-wal", "-shm"):
            w.put(XS / "state" / f"{name}{tail}", "x")
        w.put(XS / "state" / intake_mark.NAME, "")  # the empty file beside them goes too
        assert delete(w)[0] == 0, w.text()
        assert not w.left(XS / "state" / intake_mark.NAME)
        mine = [Path(p).name for p in w.fs.removed if Path(p).name.startswith(name)]
        assert mine == [f"{name}-wal", f"{name}-shm", name]


def test_the_list_names_the_four_groups_with_sizes_and_deletes_nothing() -> None:
    w = data_world()
    assert purge(w) == 0
    text = w.text()
    assert (
        f"PURGE MY DATA plan (install {IID})" in text
        and "DRY RUN: nothing was deleted" in text
        and "DELETE MY DATA" in text
    )
    for line in (
        "  uploads: 16 files",  # 15 + World's own precious.txt
        "  backups: 2 files, 2.0 MB",
        "  adopt.log: 1 file,",
        "  database: 3 files",
        f"    {XS / 'backup/state-20261204-030000-daily/crewhub.db'} (2.0 MB)",
        f"    {XS / 'adopt.log'} (16 bytes)",
        f"    {XS / 'state/write-boundary.db'} (2 bytes)",
        "    ... and 4 more",  # uploads: 12 shown, the rest counted
        service_purge.service_remove.NOT_GONE,
        f"  {XS / 'state/.owner.lock'}",
        f"  {XS / 'run'} (0 entries)",
        "the key files the running service made in",
    ):
        assert line in text, line
    assert "never printed" not in text  # names only, never content
    assert (
        w.fs.removed == [] and w.run.calls == []
    )  # nothing deleted, nothing stopped, at a terminal too
    w.out.clear()
    assert (
        purge(w, "--all") == 0
        and "... and" not in w.text()
        and str(XS / "uploads/t/14.png") in w.text()
    )


def test_what_is_not_a_plain_file_of_ours_with_one_link_stays_and_is_named() -> None:
    w = data_world()
    w.fs.link(XS / "uploads/elsewhere", "/etc/passwd")
    w.put(XS / "backup/uploads-20261204-030000.tar", "tar")
    w.fs._node(XS / "backup/uploads-20261204-030000.tar").nlink = 2
    w.put(XS / "uploads/theirs.txt", "x")
    w.fs._node(XS / "uploads/theirs.txt").uid = os.getuid() + 1
    w.fs._dirnode(XS / "uploads").entries["sock"] = Node("other")
    w.fs._dirnode(XS / "run").entries["api.sock"] = Node("other")
    assert purge(w) == 0
    text = w.text()
    listed = [line for line in w.out if line.startswith("    ")]
    for path, reason in (
        ("uploads/elsewhere", "a symbolic link: never followed, never deleted"),
        ("backup/uploads-20261204-030000.tar", "it has 2 hard links"),
        ("uploads/theirs.txt", "not owned by you"),
        ("uploads/sock", "not a plain file"),
    ):
        assert f"  stays: {XS / path} ({reason}" in text, path
        assert not any(str(XS / path) in line for line in listed), path
    assert (
        "api.sock" not in text and f"  {XS / 'run'} (1 entries)" in text
    )  # run/ is never walked: only counted under NOT_GONE
    assert w.fs.removed == []


def test_a_link_on_the_way_or_too_many_entries_refuses_and_lists_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    w = data_world()
    w.fs.rmtree(XS / "backup")
    w.fs.link(XS / "backup", "/somewhere/else")
    assert purge(w) == 6 and "PURGE MY DATA plan" not in w.text()
    assert "is not a folder" in capsys.readouterr().err
    w = data_world()
    monkeypatch.setattr(service_purge, "MAX_ENTRIES", 10)
    assert purge(w) == 6 and "PURGE MY DATA plan" not in w.text()
    assert (
        "more than 10 entries: nothing was listed, nothing was removed" in capsys.readouterr().err
    )
    w = data_world()
    w.fs.unlink(XC / "service.json")
    assert purge(w) == 6 and "no identity" in capsys.readouterr().err and w.fs.removed == []


def data_with_keys() -> World:
    """data_world plus the service's key record (road A): one key it made for THIS install."""
    w = data_world()
    w.key_record = [("host-x.key", sha("never printed"), IID)]
    return w


def stops(w: World) -> list[list[str]]:
    return [c for c in w.run.systemctl() if c[0] in ("stop", "disable", "start", "enable")]


def test_without_the_exact_answers_nothing_is_stopped_or_removed() -> None:
    """S8, rows 1-3: no terminal is a dry run; a wrong id asks nothing more; a word that is not exactly DELETE MY DATA refuses (exit 6)."""
    w = data_with_keys()
    assert purge(w) == 0 and "DRY RUN: nothing was deleted" in w.text()
    w.during_prompt = lambda: None
    for typed_id in (
        IID[:-1],
        f" {IID}",
        f"{IID} ",
        f"{IID}\t",
    ):  # exact: padding refuses (only a trailing CR or LF is taken off)
        code, asked = delete(w, typed_id, WORD)
        assert (code, len(asked)) == (6, 1), typed_id
    w.during_prompt = lambda: None
    for word in (
        "delete my data",
        "DELETE  MY DATA",
        "DELETE MY DATA ",
        " DELETE MY DATA",
        "DELETE MY DAT",
    ):
        code, asked = delete(w, IID, word)
        assert (code, len(asked)) == (6, 2), word
        assert (
            "22 files" in asked[1] and "Your backups go too" in asked[1]
        )  # the count of the list: 16 uploads, 2 backups, adopt.log, 3 database files
    assert w.fs.removed == [] and stops(w) == []


@pytest.mark.parametrize(
    "rel",
    [
        "update/IN-PROGRESS",
        "state/crewhub.db.restoring",
        "uploads.restoring/x",
        "uploads.tar.restoring",
    ],
)
def test_an_update_or_a_cut_restore_refuses_before_anything(
    rel: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """S7, row 7: refused before the list, the questions and the stop."""
    w = data_with_keys()
    w.put(XS / rel, "x")
    code, asked = delete(w)
    assert (code, asked) == (
        6,
        [],
    ) and "nothing was stopped, nothing was removed" in capsys.readouterr().err
    assert w.fs.removed == [] and w.run.calls == []


def test_a_failed_stop_a_lock_that_is_not_the_proof_a_holder_or_docker_removes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S6 and S7, rows 4-6: each refusal comes after the answers and removes nothing; after the stop it says the service is left stopped."""
    w = data_with_keys()
    w.run.when_has("stop", code=1)
    assert (
        delete(w)[0] == 6
        and "could not stop the service: nothing was removed" in capsys.readouterr().err
    )
    w = data_with_keys()
    w.fs.held.add(str(XS / "state/.owner.lock"))
    assert delete(w)[0] == 6 and "still holds the owner lock" in capsys.readouterr().err
    w = data_with_keys()
    w.during_prompt = lambda: (
        w.fs.unlink(XS / "state/.owner.lock"),
        w.put(XS / "state/.owner.lock", ""),
    )
    assert delete(w)[0] == 6 and "not the one the plan recorded" in capsys.readouterr().err
    w = (
        data_with_keys()
    )  # P2 b: a marker that appears while the questions wait is seen again once the lock is held
    w.during_prompt = lambda: w.put(XS / "update/IN-PROGRESS", "j1")
    assert delete(w)[0] == 6 and w.fs.removed == []
    assert (
        "an update is in progress" in (err := capsys.readouterr().err) and "is left stopped" in err
    )
    w = data_with_keys()
    w.fs.unlink(XS / "state/.owner.lock")
    assert delete(w)[0] == 6 and "owner lock file is missing" in capsys.readouterr().err
    w = data_with_keys()
    holder = os.getpid() + 1  # never our own pid: the purge drops that one from the holders
    assert delete(w, holders=[holder])[0] == 6
    assert (
        f"(pid {holder}): nothing was removed (the service was stopped and is left stopped"
        in capsys.readouterr().err
    )
    w = data_with_keys()
    w.run.when_has("ps", "-a", out="c1\n")
    w.run.when_has("inspect", out=f"/web\t{HOME / '.local/state'}\t\n")
    assert delete(w, docker="/usr/bin/docker")[0] == 6
    assert (
        "container web covers the data folder" in capsys.readouterr().err
        and stops(w) == []
        and w.fs.removed == []
    )


def test_the_full_run_deletes_exactly_the_list_in_order_and_leaves_the_service_stopped() -> None:
    """Rows 11, 13, 15 and the keys of row 12: the database first (write-ahead log and index before the file; the write-boundary record too), the recorded key,
    adopt.log, the uploads, the backups, then the empty folders. Everything else stays; nothing is disabled or started; no content, key or hash is printed."""
    w = data_with_keys()
    w.put(XC / "secrets/agent-mine.key", "a person's key, never recorded")
    before = {
        p: w.fs.digest(p)
        for p in (
            XC / "secrets/plugin-secrets.key",
            XC / "host.toml",
            XC / "service.json",
            XC / "install-inventory.json",
        )
    }
    code, asked = delete(w)
    assert code == 0, w.text()
    state = XS / "state"
    *removed, last = w.fs.removed
    assert last == str(state / "removed-on-purpose")  # CL-962: made by this run, gone at its end
    assert removed[:5] == [
        str(state / n) for n in ("crewhub.db-wal", "crewhub.db", "write-boundary.db")
    ] + [str(XC / "secrets/host-x.key"), str(XS / "adopt.log")]
    daily = XS / "backup/state-20261204-030000-daily"
    assert removed[5:] == [
        str(XS / "uploads/precious.txt"), *(str(XS / f"uploads/t/{i:02d}.png") for i in range(15)),
        str(daily / "SHA256SUMS"), str(daily / "crewhub.db"),
        str(daily), str(XS / "uploads/t"),  # then the folders, deepest first, each only when empty
    ]  # fmt: skip
    places = (
        XS / "uploads",
        XS / "backup",
        XS / "adopt.log",
        XC / "secrets/host-x.key",
        *(state / n for n in service_purge.DATABASE_FILES),
    )
    assert all(any(Path(r) == p or p in Path(r).parents for p in places) for r in removed)  # S1
    for stays in (
        XS / "uploads",
        XS / "backup",
        state,
        state / ".owner.lock",
        state / ".owner-lock-v1",
        XS / "run",
        XC / "secrets/agent-mine.key",
        *before,
    ):
        assert w.fs.exists(stays), stays
    assert all(w.fs.digest(p) == d for p, d in before.items())
    assert stops(w) == [
        ["stop", *service_cmd.UNITS]
    ]  # every unit, stopped, never disabled, never started again
    assert (
        len(w.record_read) == 1
        and ["stop", *service_cmd.UNITS] in w.record_read[0][0]
        and w.record_read[0][1] == 1
    )  # the record: after the stop, lock held
    assert all(w.fs.removes_with_lock)
    text = w.text()
    for line in (
        "crewhub data is removed: 23 files",
        "  database: 3 files",
        "  the keys the service made for this install: 1 file",
        "  uploads: 16 files",
        "  backups: 2 files",
        "hashing: 22 of 22 files",
        "The service is stopped. crewhub service start runs it again with an empty database",
        "the keys the running service made stay in",  # the person's own agent-mine.key is named, never removed
    ):
        assert line in text, line
    assert (
        "never printed" not in text
        and "a person's key" not in text
        and sha("never printed") not in text
    )  # S11


def test_road_a_only_the_keys_the_record_names_for_this_install_with_their_hash() -> None:
    """Row 12: another install's key, a key with another sha256 and a name that is not a key file stay; a key the record does not name is never looked for."""
    w = data_world()
    w.put(XC / "secrets/host-y.key", "y")
    w.put(XC / "secrets/agent-z.key", "z")
    w.key_record = [
        ("host-x.key", sha("never printed"), "another-install"),
        ("host-y.key", sha("not y"), IID),
        ("../host.toml", sha("host"), IID),
    ]
    assert delete(w)[0] == 1  # P2 a: a key that stays and is named makes the run partial
    assert not any("secrets" in r for r in w.fs.removed)
    text = w.text()
    assert "only PARTLY removed" in text
    assert (
        "its record names another install" in text
        and f"service key {XC / 'secrets/host-y.key'} (not the file the service made: it changed)"
        in text
    )
    assert "which is not a key file of" in text and w.fs.exists(XC / "host.toml")


def test_what_changed_after_the_list_is_left_and_named_and_an_unknown_answer_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S5 and S12, rows 8, 9, 14 and Q7 as outside review round 1 decided: a file that grew is left, a file rewritten in place with the same size (a new mtime) is left,
    a file added is never added; the database written in place (another size and time, the same file) still goes; an answer remove_if does not know stops
    the loop. Each leaves `only PARTLY removed` and exit 1."""
    w = data_with_keys()
    mtimes = clock(w)

    def meanwhile() -> None:
        w.fs._node(XS / "uploads/t/00.png").live += b"more"  # another size: left
        node = w.fs._node(XS / "uploads/t/01.png")
        node.live, mtimes[node.inode] = b"q" * 1001, 5  # same inode, same size, written again: LEFT
        db = w.fs._node(XS / "state/crewhub.db")
        db.live, mtimes[db.inode] = (
            b"checkpointed",
            6,
        )  # the database: the service writes it until the stop; still deleted
        w.key_record = [("host-x.key", sha("never printed"), IID)]
        w.put(XS / "uploads/t/new.png", "new")  # appeared after the list: never added

    w.during_prompt = meanwhile
    assert delete(w)[0] == 1
    text = w.text()
    assert (
        "only PARTLY removed" in text
        and f"left in place: {XS / 'uploads/t/00.png'} (it changed since the plan" in text
    )
    assert f"left in place: {XS / 'uploads/t/new.png'} (it appeared after the plan" in text
    assert f"left in place: {XS / 'uploads/t/01.png'} (it changed since the plan" in text
    assert (
        str(XS / "state/crewhub.db") in w.fs.removed
        and str(XC / "secrets/host-x.key") in w.fs.removed
    )
    assert w.fs.exists(XS / "uploads/t/01.png") and w.fs.exists(XS / "uploads/t/new.png")
    assert service_purge.service_remove.NOT_GONE in text
    w = data_with_keys()
    real = w.fs.remove_if
    monkeypatch.setattr(
        w.fs, "remove_if", lambda path, *a: "busy" if path == XS / "adopt.log" else real(path, *a)
    )
    assert delete(w)[0] == 1
    assert f"STOPPED: the delete stopped at {XS / 'adopt.log'}" in w.text() and not any(
        "uploads" in r for r in w.fs.removed
    )


def test_start_also_starts_the_timers_and_a_mac_agent_only_when_not_loaded() -> None:
    """Q3: `crewhub service start` brings back what the purge stopped: the two timers (Linux), the probe's and backup's agents when they are not loaded (macOS)."""
    run = Recorder()
    deps = service_cmd.Deps(home=Path("/home/u"), run=run, platform="linux", is_wsl=False)
    assert service_cmd._start_timers(deps, service_cmd.Names(False), list(service_cmd.UNITS))
    assert run.systemctl() == [["start", "crewhub-team-probe.timer", "crewhub-backup.timer"]]
    run = Recorder()
    mac = service_cmd.Names(True)
    run.when_has("print", f"gui/{os.getuid()}/{mac.label(mac.probe)}", code=113)
    run.when_has(
        "print", f"gui/{os.getuid()}/{mac.label(mac.backup_job)}", code=0, out="state = waiting\n"
    )
    deps = service_cmd.Deps(home=Path("/home/u"), run=run, platform="darwin")
    assert service_cmd._start_timers(deps, mac, list(mac.units))
    acted = [c for c in run.calls if "bootstrap" in c or "kickstart" in c]
    assert (
        len(acted) == 1 and "bootstrap" in acted[0] and acted[0][-1].endswith(mac.probe)
    )  # the loaded backup agent is left alone
    run = Recorder()
    run.when_has("start", code=1)
    linux = service_cmd.Deps(
        home=Path("/home/u"), run=run, platform="linux", is_wsl=False, out=lambda _t: None
    )
    assert not service_cmd._start_timers(linux, service_cmd.Names(False), list(service_cmd.UNITS))


def test_the_key_record_is_read_only_from_the_planned_database_and_uninstall_ignores_the_mtime() -> (
    None
):
    """P1 b (outside review round 1): the record is read only after the hash pass, from the very database of the plan, which must still be that file right before and
    right after the read; otherwise no key is removed, the stays line says why, and the run is partial. And the coordinator's row: the new mtime_ns of
    service_fs.Stat takes no part in equality, so uninstall removes a file whose mtime changed exactly as before."""
    w = (
        data_with_keys()
    )  # the database replaced (another inode) while the questions wait: its record is never read
    w.during_prompt = lambda: (
        w.fs.unlink(XS / "state/crewhub.db"),
        w.put(XS / "state/crewhub.db", "db"),
    )
    assert delete(w)[0] == 1 and w.record_read == [] and w.fs.exists(XC / "secrets/host-x.key")
    assert "is not the database of the plan any more" in w.text()
    w = data_with_keys()  # replaced after it passed the hash pass, before the read: the look right before the read stops it, nothing is read
    hashed = w.fs.digest

    def digest_then_swap(path: Path) -> str | None:
        got = hashed(path)
        if path == XS / "adopt.log" and w.record_read == [] and stops(w):
            # later in the hash pass: the database already passed its look after the hash, so only the look before the read can see this
            w.fs.unlink(XS / "state/crewhub.db")
            w.put(XS / "state/crewhub.db", "db")
        return got

    w.fs.digest = digest_then_swap  # type: ignore[method-assign]
    assert delete(w)[0] == 1 and w.record_read == [] and w.fs.exists(XC / "secrets/host-x.key")
    assert "checked right before its record was read" in w.text()
    w = data_with_keys()  # replaced WHILE the record is read: the rows are dropped
    swap = lambda: (w.fs.unlink(XS / "state/crewhub.db"), w.put(XS / "state/crewhub.db", "x"))  # noqa: E731
    assert delete(w, during_read=swap)[0] == 1 and len(w.record_read) == 1
    assert "was replaced while its record was read" in w.text() and w.fs.exists(
        XC / "secrets/host-x.key"
    )
    a, b = (service_fs.Stat("file", 1, 2, 0o600, 3, 1, 7, mtime_ns=t) for t in (1, 2))
    assert a == b and hash(a) == hash(
        b
    )  # every caller that compares a Stat (the update's wrapper check) compares as before
    w = World()
    mtimes = clock(w)

    def touched() -> None:
        for path in (XS / "state/crewhub.db", UNITS / "crewhub.service"):
            mtimes[w.fs._node(path).inode] = 99  # touched after the plan, otherwise the same file

    w.during_prompt = touched
    assert w.uninstall("--purge-data") == 0
    assert (
        str(XS / "state/crewhub.db") in w.fs.removed
        and str(UNITS / "crewhub.service") in w.fs.removed
    )


def test_a_rewrite_during_the_hash_leaves_the_file_named_and_the_run_partial() -> None:
    """Outside review round 2, look 1: a file written again WHILE it is hashed (another mtime right after the digest) is left and named; the rest goes; exit 1."""
    w = data_with_keys()
    mtimes = clock(w)
    hashed = w.fs.digest
    victim = XS / "uploads/t/01.png"

    def digest_then_touch(path: Path) -> str | None:
        got = hashed(path)
        if path == victim:
            mtimes[w.fs._node(path).inode] = (
                7  # written during the hash: same bytes would hash the same, the time tells
            )
        return got

    w.fs.digest = digest_then_touch  # type: ignore[method-assign]
    assert delete(w)[0] == 1
    text = w.text()
    assert (
        "only PARTLY removed" in text
        and f"left in place: {victim} (it changed since the plan" in text
    )
    assert w.fs.exists(victim) and str(victim) not in w.fs.removed
    assert str(XS / "uploads/t/00.png") in w.fs.removed and str(XS / "adopt.log") in w.fs.removed


def test_a_touch_or_rewrite_between_the_hash_and_the_delete_leaves_the_file_named_and_the_run_partial() -> (
    None
):
    """Outside review round 2, look 2: after the hash pass (once the database is deleted), one file is touched and one rewritten with the same size; neither reaches
    remove_if, both are left and named, the rest goes; exit 1."""
    w = data_with_keys()
    mtimes = clock(w)
    real = w.fs.remove_if
    touched, rewritten = XS / "uploads/t/00.png", XS / "uploads/t/01.png"
    asked: list[Path] = []

    def remove_then_change(path: Path, *a):  # noqa: ANN202
        asked.append(path)
        if path == XS / "state/crewhub.db-wal":  # the first delete: the hash pass is over
            mtimes[w.fs._node(touched).inode] = 8
            node = w.fs._node(rewritten)
            node.live, mtimes[node.inode] = b"r" * len(node.live), 9
        return real(path, *a)

    w.fs.remove_if = remove_then_change  # type: ignore[method-assign]
    assert delete(w)[0] == 1
    text = w.text()
    assert "only PARTLY removed" in text
    for path in (touched, rewritten):
        assert (
            f"left in place: {path} (it changed after it was hashed" in text
            and w.fs.exists(path)
            and path not in asked
        )
    assert str(XS / "adopt.log") in w.fs.removed and str(XS / "state/crewhub.db") in w.fs.removed


@pytest.mark.parametrize("folder", ["before-anew-20261220T101112Z", "crewhub-rescued-20261220-1"])
def test_an_older_copy_of_the_database_that_stays_is_said(folder: str) -> None:
    """crewhub does not start beside it, so the person never hears "removed" or "empty database"."""
    w = World()
    older = XS / "state" / folder / "crewhub.db"
    w.put(older, "an older database")
    plain, asked_at = w.deps, []

    def deps() -> service_cmd.Deps:
        made = plain()
        made.ran_before = lambda _lay, release: asked_at.append(release) or "it ran here: PATH."
        return made

    w.deps = deps  # type: ignore[method-assign]
    assert delete(w)[0] == 1 and w.left(older) and len(asked_at) == 1
    text = w.text()
    assert "crewhub data is only PARTLY removed" in text and "with an empty database" not in text
    assert (
        f"An older copy of a database is still in {older.parent}. crewhub does not start beside"
        " it. Remove that folder yourself, or run crewhub service begin-anew."
    ) in text


def test_after_a_purge_the_answer_of_a_start_is_said_when_there_is_no_such_folder() -> None:
    w = World()
    plain = w.deps

    def deps() -> service_cmd.Deps:
        made = plain()
        made.ran_before = lambda _lay, _release: "crewhub cannot see whether it is there."
        return made

    w.deps = deps  # type: ignore[method-assign]
    assert delete(w)[0] == 1
    text = w.text()
    assert "crewhub does not start now: crewhub cannot see whether it is there." in text
    assert "PARTLY" in text and "with an empty database" not in text
