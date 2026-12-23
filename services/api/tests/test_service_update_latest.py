"""CL-586: `crewhub service update --latest` and the update road finding Homebrew's minisign on a Mac. In memory: a fake dl server (a dict of what each address answers), the update
world of test_service_update.py (faked systemd, disk and migration), no network. An older or the same latest, a wrong signature and a plain-http address are one sentence with nothing
changed and no download folder left; a good release reaches the update road and is installed; on a faked Mac the minisign lookup has /opt/homebrew/bin after the system places."""

import hashlib
import json
import sys
from pathlib import Path

import pytest
import service_extract
import service_update

from test_service_commands import fake_tools  # noqa: F401  (autouse, as in test_service_update)
from test_service_update import WRAPPER, XC, XD, XS, World, service_cmd, wrapper_text

BASE = "https://dl.test"


def dl_server(world: World, latest: str, tag: str = "v2") -> tuple[dict[str, bytes], list[str]]:
    """What the fake dl.crewhub.dev answers, from the files the world has in /dl; and the list of what was asked for."""
    files = {
        f"{BASE}/releases/latest": f"{latest}\n".encode(),
        f"{BASE}/releases/{tag}/crewhub-loops-{tag}.tar.gz": world.fs.read_bytes(
            world.dl / "crewhub-loops-v2.tar.gz", 1 << 26
        ),
        f"{BASE}/releases/{tag}/SHA256SUMS": world.fs.read_bytes(world.dl / "SHA256SUMS"),
        f"{BASE}/releases/{tag}/SHA256SUMS.minisig": world.fs.read_bytes(
            world.dl / "SHA256SUMS.minisig"
        ),
    }
    asked: list[str] = []

    def download(fs, url: str, dest: Path, max_bytes: int) -> None:  # noqa: ANN001
        asked.append(url)
        if url not in files or len(files[url]) > max_bytes:
            raise service_cmd.Refused(f"could not download {url}")
        fs.write_new(dest, files[url])

    world.download = download  # type: ignore[attr-defined]
    return files, asked


def latest(world: World, said: list[str], base: str = BASE) -> int:
    return world.update("--latest", download=world.download, release_base=base, out=said.append)  # type: ignore[attr-defined]


def left_over(world: World) -> list[str]:
    return [n for n in world.fs.listdir(XS / "update") if n.startswith("latest-")]


def test_update_latest_refuses_what_it_must_and_installs_a_good_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the same release: nothing to do, and only the list was read
    world, said = World(), []
    _, asked = dl_server(world, "v1")
    launcher = str(
        XD / "bin/crewhub-launch"
    )  # an entry of ANOTHER file, with a hash that is not the file's: the refresh must never adopt it
    world.fs.write_new(
        XC / "install-inventory.json.new",
        json.dumps({"v": 1, "files": [{"path": launcher, "sha256": "0" * 64}]}).encode(),
    )
    world.fs.rename(
        XC / "install-inventory.json.new", XC / "install-inventory.json", overwrite=True
    )
    assert latest(world, said) == 0 and any(
        t.startswith("already on v1; refreshed: the `crewhub` command") for t in said
    )
    assert asked == [f"{BASE}/releases/latest"] and not left_over(world) and world.pointer() == "v1"
    # the OLD-form command was rewritten (exact bytes), the inventory knows its new hash; a second run refreshes nothing
    assert world.fs.read_bytes(WRAPPER) == wrapper_text("v2")
    inventory = json.loads(world.fs.read_bytes(XC / "install-inventory.json"))
    assert {f["path"]: f["sha256"] for f in inventory["files"]}[str(WRAPPER)] == world.fs.sha256(
        WRAPPER
    )
    assert {f["path"]: f["sha256"] for f in inventory["files"]}[launcher] == "0" * 64, (
        "only the command's entry is rehashed"
    )
    said.clear()
    assert latest(world, said) == 0 and said == ["already on v1; nothing needed a refresh"]
    # a run cut after the rewrite and before the record was written: the command is current but its entry is stale; the next --latest repairs it (and only it)
    stale = json.loads(world.fs.read_bytes(XC / "install-inventory.json"))
    for f in stale["files"]:
        if f["path"] == str(WRAPPER):
            f["sha256"] = "1" * 64
    world.fs.write_new(XC / "install-inventory.json.new", json.dumps(stale).encode())
    world.fs.rename(
        XC / "install-inventory.json.new", XC / "install-inventory.json", overwrite=True
    )
    said.clear()
    assert latest(world, said) == 0 and said == [
        "already on v1; refreshed: the install's record of the `crewhub` command"
    ]
    inventory = json.loads(world.fs.read_bytes(XC / "install-inventory.json"))
    assert {f["path"]: f["sha256"] for f in inventory["files"]} == {
        launcher: "0" * 64,
        str(WRAPPER): world.fs.sha256(WRAPPER),
    }
    assert (
        json.loads(world.fs.read_bytes(XC / "service.json"))["inventory_sha256"]
        == hashlib.sha256(world.fs.read_bytes(XC / "install-inventory.json")).hexdigest()
    )
    said.clear()
    assert latest(world, said) == 0 and said == ["already on v1; nothing needed a refresh"]
    # a command that is not this install's (another install's program) is left as it is, named, and nothing is refreshed
    world, said = World(), []
    dl_server(world, "v1")
    foreign = wrapper_text("v1").replace(str(XD).encode(), b"/home/u/.local/share/other-install")
    world.fs.unlink(WRAPPER)
    world.fs.write_new(WRAPPER, foreign)
    assert latest(world, said) == 0 and world.fs.read_bytes(WRAPPER) == foreign
    assert (
        any("belongs to something else" in t for t in said)
        and said[-1] == "already on v1; nothing needed a refresh"
    )
    # the list itself cannot be fetched (it may leave a half-written file): refused, no download folder left
    world, said = World(), []

    def half(fs, url: str, dest: Path, max_bytes: int) -> None:  # noqa: ANN001
        fs.write_new(dest, b"v")  # a half-written file, then the connection drops
        raise service_cmd.Refused(f"could not download {url}")

    world.download = half  # type: ignore[attr-defined]
    real_rmdir = world.fs.rmdir

    def rmdir(
        path: Path,
    ) -> None:  # a real folder is not removed while a file is in it (the fake's is)
        if world.fs.listdir(path):
            raise OSError("not empty")
        real_rmdir(path)

    world.fs.rmdir = rmdir  # type: ignore[method-assign]
    assert latest(world, said) == 6 and not left_over(world)
    # an older one: refused, nothing changed
    world, said = World(), []
    _, asked = dl_server(world, "v0")
    assert latest(world, said) == 6 and world.pointer() == "v1" and not left_over(world)
    assert asked == [f"{BASE}/releases/latest"], "the tarball is not even fetched"
    # an address that is plain http to another computer: refused before anything is fetched
    world, said = World(), []
    _, asked = dl_server(world, "v2")
    assert latest(world, said, "http://dl.example.com") == 6 and asked == []
    # a signature that does not verify with the pinned key: refused, nothing installed, no download folder left
    world, said = World(), []
    dl_server(world, "v2")
    world.run.rules.insert(0, (lambda argv: argv[:2] == ["/usr/bin/minisign", "-V"], (1, "")))
    assert latest(world, said) == 6 and world.pointer() == "v1" and not left_over(world)
    assert not world.fs.exists(service_cmd.Layout(Path("/home/u")).xd / "releases/v2")
    # a good release: the four files over https, then the existing update road
    world, said = World(), []
    _, asked = dl_server(world, "v2")
    assert latest(world, said) == 0 and world.pointer() == "v2" and not left_over(world)
    assert asked == [
        f"{BASE}/releases/latest",
        f"{BASE}/releases/v2/crewhub-loops-v2.tar.gz",
        f"{BASE}/releases/v2/SHA256SUMS",
        f"{BASE}/releases/v2/SHA256SUMS.minisig",
    ]
    # --latest and a tarball together are refused; without --latest the command is as it was
    assert World().update("--latest", "/dl/crewhub-loops-v2.tar.gz") == 6
    assert World().update_new() == 0
    # Homebrew's minisign: only on a Mac, after the two system places
    assert service_extract.minisign_candidates("darwin") == (
        "/usr/bin/minisign",
        "/usr/local/bin/minisign",
        "/opt/homebrew/bin/minisign",
    )
    assert service_extract.minisign_candidates("linux") == service_extract.MINISIGN
    monkeypatch.setattr(
        "os.path.isfile", lambda p: p == "/opt/homebrew/bin/minisign"
    )  # only Homebrew's copy exists
    monkeypatch.setattr("os.access", lambda p, m: True)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert service_cmd._real_minisign() == "/opt/homebrew/bin/minisign"
    monkeypatch.setattr(sys, "platform", "linux")
    assert service_cmd._real_minisign() is None
    assert service_update.TAG_RE.fullmatch("v2026.10.30")


def test_update_latest_goes_on_without_a_plugin_that_was_named() -> None:
    world = World()
    world.fs.put(XD / "releases/v1/plugins/notes/plugin.json", '{"sdk": 1}')
    world.fs.sync_all()
    dl_server(world, "v2")
    said: list[str] = []
    assert latest(world, said) == 6 and world.pointer() == "v1" and not left_over(world)
    given = {"download": world.download, "release_base": BASE, "out": said.append}  # type: ignore[attr-defined]
    assert world.update("--latest", "--leave-out", "notes", **given) == 0
    assert world.pointer() == "v2" and not left_over(world)
