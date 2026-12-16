"""CL-762: after `uninstall --purge-data` and a new install, the keys the first install's service made are still in the secrets folder; the new database does not know
them, so they are `attention` and the host watch and the postman never start. The product now SAYS so, and nothing else changes:

- the API's key task writes `run/keys-attention` with the FILE NAMES of the jobs' keys on attention (never a key or a digest) and removes it as soon as there are none;
- `crewhub service status` prints one `keys: ATTENTION` line for it, never a RED line: its exit code is byte for byte what it was, in every state of that file;
- the purge's result says in one sentence that the keys the running service made stay, and to move them away before a new install.

In memory where the code has a seam: a fake key store and an in-memory database for the API's key words, a pure parser for the file's bytes, FakeFs
for the purge. Real files under the test's temporary folder only where the code under test calls os.* itself (said at each section)."""

import logging
import os
import sys
from pathlib import Path

import pytest

from crewhub_loops import service_provision as sp
from test_service_commands import (  # noqa: F401  (fake_tools: the autouse fixture that finds no real tool)
    fake_tools,
    service_cmd,
)
from test_service_provision import (  # noqa: F401  (the autouse fixture)
    FakeStore,
    database,
    the_owner_is_owner_id,
)
from test_service_remove import XC, XS, World
from test_service_status_probe import PROBE, WHEN, linux, props, run_status

JOB_KEYS = ["host-box.key", "agent-builder.key", "agent-postman.key", "agent-team-probe.key"]


# ---- the API: the file names, written, removed ----
# The writer (`write_attention`, `clear_attention`, `clear_attention_at_start`) works with os.open/os.write/os.replace/os.unlink on the run folder, with no
# file-system seam (as `write_ready` and `auth/owner.py`'s `write_state_file`, whose rows do the same). Each row below asserts what the OPERATING SYSTEM does,
# which a fake would only repeat: the file's mode 0600 and that nothing else is left in the folder; the same inode when nothing changed; an exclusive create
# next to a stale temporary name; a rename onto a folder (IsADirectoryError); an unlink in a folder without write permission (PermissionError). So they use a
# real file under the test's own temporary folder. The key words themselves (the tick, `jobs_attention`) are in memory.


def test_the_keys_left_by_a_purged_install_are_named_in_the_file_and_the_file_goes_once_they_are_moved_away(
    tmp_path: Path,
) -> None:
    first_db, store = database(lead=False, owner=False), FakeStore()
    assert (
        sp.jobs_attention(sp.tick(first_db, store, "box"), "box") == []
    )  # the first install made them
    fresh = database(
        lead=False, owner=False
    )  # the purge removed the database; a new install starts an empty one
    after = sp.tick(fresh, store, "box")
    assert sp.jobs_attention(after, "box") == JOB_KEYS and not sp.jobs_ready(after, "box")
    said = sp.say_attention(tmp_path, sp.jobs_attention(after, "box"), None)
    path = tmp_path / sp.ATTENTION_FILE
    assert said == JOB_KEYS
    assert (
        path.read_bytes()
        == b"host-box.key\nagent-builder.key\nagent-postman.key\nagent-team-probe.key\n"
    )  # names only
    assert path.stat().st_mode & 0o777 == 0o600 and sorted(os.listdir(tmp_path)) == [
        sp.ATTENTION_FILE
    ]
    # the same names again: the folder is not touched
    inode = path.stat().st_ino
    assert sp.say_attention(tmp_path, JOB_KEYS, said) == JOB_KEYS and path.stat().st_ino == inode
    # the person moves the files away: the next round makes and registers new keys, the jobs are ready, the file goes
    for name in list(store.files):
        del store.files[name]
    again = sp.tick(fresh, store, "box")
    assert sp.jobs_ready(again, "box") and sp.jobs_attention(again, "box") == []
    assert sp.say_attention(tmp_path, sp.jobs_attention(again, "box"), said) is None
    assert not path.exists()


def test_only_the_jobs_keys_are_named_and_a_lead_key_on_attention_is_not() -> None:
    words = {name: "kept" for name in JOB_KEYS} | {
        "agent-crewhub-lead.key": "attention",
        "admin-crewhub-lead.key": "attention",
    }
    assert sp.jobs_attention(sp.Tick(words=words), "box") == []
    words["agent-postman.key"] = "attention"
    words["host-box.key"] = "waiting"
    assert sp.jobs_attention(sp.Tick(words=words), "box") == ["agent-postman.key"]


def test_the_start_clears_an_old_file_and_a_write_that_fails_never_raises_and_leaves_no_file(
    tmp_path: Path,
) -> None:
    sp.write_attention(tmp_path, ["agent-builder.key"])
    sp.clear_attention(tmp_path)
    sp.clear_attention(tmp_path)  # nothing there: no error
    assert os.listdir(tmp_path) == []
    (
        tmp_path / sp.ATTENTION_FILE
    ).mkdir()  # a folder of that name: the rename fails, and so does the removal
    assert sp.say_attention(tmp_path, ["agent-builder.key"], None) is None
    assert os.listdir(tmp_path) == [sp.ATTENTION_FILE]  # no temporary file is left


def test_a_temporary_file_left_by_a_killed_process_with_the_same_pid_never_blocks_a_write(
    tmp_path: Path,
) -> None:
    (tmp_path / f".{sp.ATTENTION_FILE}.{os.getpid()}.tmp").write_bytes(
        b""
    )  # the name the old code used, left by a killed run
    assert sp.say_attention(tmp_path, ["agent-builder.key"], None) == ["agent-builder.key"]
    assert (tmp_path / sp.ATTENTION_FILE).read_bytes() == b"agent-builder.key\n"


def test_a_short_write_is_finished_and_a_write_without_progress_publishes_nothing_and_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = os.write
    monkeypatch.setattr(
        sp.os, "write", lambda fd, data: real_write(fd, bytes(data[:5]))
    )  # at most 5 bytes per call
    assert sp.say_attention(tmp_path, JOB_KEYS, None) == JOB_KEYS
    monkeypatch.undo()
    assert (tmp_path / sp.ATTENTION_FILE).read_bytes() == "".join(
        f"{n}\n" for n in JOB_KEYS
    ).encode()
    sp.clear_attention(tmp_path)
    monkeypatch.setattr(sp.os, "write", lambda _fd, _data: 0)  # no progress: a failure
    assert sp.say_attention(tmp_path, JOB_KEYS, None) is None  # nothing cached
    monkeypatch.undo()
    assert os.listdir(tmp_path) == []  # no file renamed into place, no temporary file left
    assert sp.say_attention(tmp_path, JOB_KEYS, None) == JOB_KEYS  # the next round tries again
    assert (tmp_path / sp.ATTENTION_FILE).read_bytes() == "".join(
        f"{n}\n" for n in JOB_KEYS
    ).encode()


@pytest.mark.parametrize("case", ["unwritable", "folder"])
def test_an_old_file_that_cannot_be_removed_at_the_start_is_logged_and_the_start_goes_on(
    tmp_path: Path, case: str, caplog: pytest.LogCaptureFixture
) -> None:
    if case == "folder":
        (tmp_path / sp.ATTENTION_FILE).mkdir()
    else:
        sp.write_attention(tmp_path, ["agent-builder.key"])
        tmp_path.chmod(0o500)  # a run folder without write permission that holds an old file
    try:
        with caplog.at_level(logging.WARNING, logger=sp.log.name):
            sp.clear_attention_at_start(tmp_path)  # never raises
    finally:
        tmp_path.chmod(0o700)
    # unlink(2) on a directory returns EPERM on Darwin and EISDIR on Linux.
    error = (
        "PermissionError"
        if case == "unwritable" or sys.platform == "darwin"
        else "IsADirectoryError"
    )
    assert [r.getMessage() for r in caplog.records if r.name == sp.log.name] == [
        f"provision: an old keys-attention could not be removed ({error})"
    ]


# ---- status: the line, and the exit code as before in every state ----
# `cmd_status` has no file-system seam (it reads with os.* directly, as it reads `owner-state`), so the rows that run the WHOLE command, and the reader's own
# link, folder, size, owner and permission checks, need a real file under the test's temporary folder. What a file's BYTES may say is judged by the pure
# `parse_keys_attention`, in memory, below.


def _before_and_after(
    tmp_path: Path, *, file: bytes = b"agent-builder.key\n", shape: str = "file", red: bool = False
):  # noqa: ANN202
    """ONE install: status without the file, then the file put in place, then status again (the same install id, the same paths)."""
    home, run, lay, manifest = linux(tmp_path)
    run.when_has("show", PROBE, out=props("inactive", "success", 0, WHEN))
    run_dir = lay.xs / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    if red:
        (run_dir / "owner-state").write_bytes(
            b"none\n"
        )  # a state that is already red: it must stay exactly as red
    before = run_status(home, run, manifest)
    target = run_dir / service_cmd.KEYS_ATTENTION_FILE
    if shape == "link":
        (tmp_path / "elsewhere").write_bytes(file)
        target.symlink_to(tmp_path / "elsewhere")
    elif shape == "folder":
        target.mkdir()
        (target / "agent-builder.key").write_bytes(b"")
    else:
        target.write_bytes(file)
        if shape == "unreadable":
            target.chmod(0)
    return before, run_status(home, run, manifest), lay


@pytest.mark.parametrize("red", [False, True])
def test_status_names_the_keys_in_one_line_and_turns_red(tmp_path: Path, red: bool) -> None:
    """CL-762 second half: the keys line comes with ONE red reason, so status exits 1 (it was 0 in the first half); without the file nothing changes."""
    (code0, before), (code, shown), lay = _before_and_after(
        tmp_path, file=b"host-box.key\nagent-builder.key\n", red=red
    )
    line = service_cmd.keys_attention_line(lay, ["host-box.key", "agent-builder.key"])
    reason = f"RED: {service_cmd.KEYS_ATTENTION_RED}"
    assert code0 == (1 if red else 0) and code == 1
    assert [x for x in shown if x not in (line, reason)] == before
    assert shown.count(reason) == 1
    assert (
        shown.count(line) == 1
        and shown.index(line)
        == next(i for i, x in enumerate(shown) if x.startswith("team probe:")) + 1
    )
    assert line == (
        f"keys: ATTENTION: host-box.key, agent-builder.key in {lay.xc / 'secrets'} are not known to this install's database, so the host watch and the postman do not start. "
        "Keys left by an earlier install whose data was purged: move those files out of that folder; the service makes new ones within seconds. "
        "After a restore: stop and ask first (docs/service.md)"
    )


@pytest.mark.parametrize("case", ["link", "folder", "too-large", "unreadable", "not-ours"])
def test_status_says_nothing_new_and_exits_as_before_for_a_file_it_cannot_trust(
    tmp_path: Path, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if (
        case == "not-ours"
    ):  # the file's owner is not the user running status (both runs see the same uid)
        real = os.getuid()
        monkeypatch.setattr(service_cmd.os, "getuid", lambda: real + 1)
    file = b"agent-builder.key\n" * 60 if case == "too-large" else b"agent-builder.key\n"
    shape = case if case in ("link", "folder", "unreadable") else "file"
    (code0, before), (code, shown), _lay = _before_and_after(tmp_path, file=file, shape=shape)
    assert code == code0 == 0
    assert shown == before
    assert not any(x.startswith("keys:") for x in shown)


@pytest.mark.parametrize(
    "raw",
    [
        b"", b"\n", b"agent-builder.key", b"agent-builder.key\n\nhost-box.key\n", b"agent-builder.key\nservice.json\n", b"../secrets/agent-builder.key\n",
        b"agent-b\xc3\xbclder.key\n", b"agent-builder.key\x1b[2J\n", b"\x1b]0;title\x07agent-builder.key\n", b"agent-builder.key\r\n", b"agent-builder.key \n",
    ],
)  # fmt: skip
def test_the_files_bytes_name_keys_only_in_the_one_shape_the_api_writes(raw: bytes) -> None:
    assert service_cmd.parse_keys_attention(raw) == []


def test_the_api_writes_exactly_what_status_reads() -> None:
    raw = "".join(f"{name}\n" for name in JOB_KEYS).encode()  # write_attention's bytes
    assert service_cmd.parse_keys_attention(raw) == JOB_KEYS


# ---- the purge: the one sentence ----

SENTENCE_START = "the keys the running service made"


def _purged_with(*names: str, keep_database: bool = False) -> World:
    w = World()
    for name in names:  # made by the running service (or by someone else): in no inventory
        w.put(XC / "secrets" / name, "k" * 32, mode=0o400)
    if keep_database:
        w.fs._node(
            XS / "state/crewhub.db"
        ).nlink = 2  # a hard-linked database: the purge keeps it on purpose
    assert w.uninstall("--purge-data") == 0
    return w


def test_the_purge_says_that_the_keys_the_service_made_stay_and_to_move_them_before_a_new_install() -> (
    None
):
    w = _purged_with("agent-builder.key", "host-box.key", "host.id", "admin-crewhub-lead.key")
    sentence = (
        f"the keys the running service made stay in {XC / 'secrets'} (admin-crewhub-lead.key, agent-builder.key, host-box.key, host.id): they belong to the database "
        "that was just removed. Move them away before you install crewhub here again."
    )
    assert w.out.count(sentence) == 1
    assert w.out.index(sentence) > max(
        i for i, x in enumerate(w.out) if x.startswith("left in place:")
    )
    assert all(
        w.left(XC / "secrets" / n) for n in ("agent-builder.key", "host-box.key", "host.id")
    )  # said, never deleted


def test_a_foreign_file_in_the_secrets_folder_is_not_named_as_the_services_key() -> None:
    w = _purged_with("agent-builder.key", "my-notes.txt", ".pending-agent-builder")
    line = next(x for x in w.out if x.startswith(SENTENCE_START))
    assert "(agent-builder.key)" in line and "my-notes.txt" not in line and ".pending" not in line
    assert any(
        x.startswith("left in place:") and "my-notes.txt" in x for x in w.out
    )  # still named where it was before
    w = _purged_with("my-notes.txt")
    assert not any(x.startswith(SENTENCE_START) for x in w.out)


def test_no_sentence_when_the_database_was_kept_the_folder_holds_no_such_key_or_without_purge() -> (
    None
):
    w = _purged_with("agent-builder.key", keep_database=True)
    assert w.left(XS / "state/crewhub.db") and not any(x.startswith(SENTENCE_START) for x in w.out)
    w = _purged_with()
    assert not any(x.startswith(SENTENCE_START) for x in w.out)
    w = World()
    w.put(XC / "secrets" / "agent-builder.key", "k" * 32, mode=0o400)
    assert w.uninstall() == 0  # without purge the keys stay with the data, as before
    assert not any(x.startswith(SENTENCE_START) for x in w.out)
