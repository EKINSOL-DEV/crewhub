"""CL-536 slice 5: `RealFs`, the production implementation of the filesystem interface the update, its recovery and the restore use, behaves like the in-memory one the power-cut
test runs (same calls, same refusals), on a few real tmp files. It is one test and it is short: the fsync calls are real, the durability model is the fake's job."""

import os
from pathlib import Path

import pytest
import service_fs


def test_realfs_matches_the_interface_the_power_cut_test_runs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "a").mkdir(parents=True)
    fs = service_fs.RealFs(home)
    a = home / "a"
    service_fs.d_create(fs, a / "f", b"hello")
    assert (
        fs.read_bytes(a / "f") == b"hello"
        and fs.exists(a / "f")
        and not fs.exists(a / "nope")
        and fs.listdir(a) == ["f"]
    )
    with pytest.raises(FileExistsError):
        fs.write_new(a / "f", b"again")  # an exclusive create never overwrites
    service_fs.d_replace(fs, a / "f", b"new")
    assert fs.read_bytes(a / "f") == b"new" and fs.listdir(a) == ["f"]  # the temporary name is gone
    service_fs.d_append(fs, a / "j", b"1\n")
    service_fs.d_append(fs, a / "j", b"2\n")
    assert fs.read_bytes(a / "j") == b"1\n2\n"
    service_fs.d_mkdir(fs, a / "d")
    service_fs.d_move(fs, a / "f", a / "d" / "moved")
    assert fs.read_bytes(a / "d" / "moved") == b"new" and not fs.exists(a / "f")
    with pytest.raises(FileExistsError):
        service_fs.d_move(fs, a / "j", a / "d" / "moved")  # a move never goes over an existing name
    assert (
        fs.copy(a / "j", a / "copy") == fs.sha256(a / "j")
        and fs.read_bytes(a / "copy") == b"1\n2\n"
    )
    # the pointer: a link replaced atomically, durable, with the checkpoints the power-cut test uses
    seen: list[str] = []
    fs.symlink(a / "cur", "one")
    service_fs.d_flip(fs, a / "cur", "two", seen.append)
    assert fs.readlink(a / "cur") == "two" and seen == [
        "before-flip",
        "renamed-before-fsync",
        "fsynced",
    ]
    # a link on any component is refused (reads anywhere, writes below HOME), and a source outside HOME can be read
    os.symlink(a, home / "link")
    for call in (
        lambda: fs.read_bytes(home / "link" / "d" / "moved"),
        lambda: fs.write_new(home / "link" / "x", b"x"),
        lambda: fs.listdir(home / "link"),
    ):
        with pytest.raises(service_fs.UnsafePath):
            call()
    outside = tmp_path / "outside.txt"
    outside.write_text("source")
    assert fs.read_bytes(outside) == b"source" and fs.sha256(outside)
    fs.rmtree(a / "d")
    assert not fs.exists(a / "d")
