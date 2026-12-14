"""CL-297 S6: how crewhub finds herdr, claude and codex under a bare PATH: version-manager folders by directory listing only, the newest node BY NUMBER, one validated setting."""

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"


def load_crewhub() -> ModuleType:
    spec = importlib.util.spec_from_file_location("crewhub", CLIENTS / "crewhub.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["crewhub"] = module
    spec.loader.exec_module(module)
    return module


def program(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(
        "#!/usr/bin/env node\nprocess.exit(0)\n"
    )  # a program itself: not a shell dispatcher
    path.chmod(0o755)
    return path


@pytest.fixture
def bare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, Path]:
    """A home with nothing in it and a PATH that finds nothing: what a Mac app from Finder has."""
    home = tmp_path / "home"
    home.mkdir()
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.delenv("CREWHUB_PROGRAM_DIRS", raising=False)
    crewhub = load_crewhub()
    # Clearing PATH does not hide the usual absolute fallback folders. Keep their
    # order and loose/strict classification, but look only inside this fake home.
    for name in ("LOOSE_PROGRAM_DIRS", "PROGRAM_DIRS"):
        monkeypatch.setattr(
            crewhub,
            name,
            tuple(
                str(home / "system" / folder.lstrip("/")) if folder.startswith("/") else folder
                for folder in getattr(crewhub, name)
            ),
        )
    return crewhub, home


def test_the_newest_node_by_number_wins_and_nothing_under_a_folder_others_may_write_is_used(
    bare: tuple[ModuleType, Path],
) -> None:
    crewhub, home = bare
    nvm = home / ".nvm" / "versions" / "node"
    old, mid, new = (program(nvm / v / "bin", "codex") for v in ("v9.11.2", "v22.9.1", "v22.22.0"))
    os.utime(old, (9e9, 9e9))  # the oldest version has the newest mtime: mtime is never read
    assert crewhub.find_program("codex") == str(
        new
    )  # 22.22.0 > 22.9.1 > 9.11.2 by number, not by text or time
    new.unlink()  # several versions, the newest does not hold the program: the newest that DOES
    assert crewhub.find_program("codex") == str(mid)
    mid.parent.chmod(0o775)  # the folder itself ...
    assert crewhub.find_program("codex") == str(old)
    mid.parent.chmod(0o755)
    (nvm / "v9.11.2").chmod(
        0o775
    )  # ... or ANY ancestor of it (an owner-owned 0755 bin under a group-writable folder is not safe): both routes are walked to /
    assert crewhub.find_program("codex") == str(mid)
    (nvm / "v9.11.2").chmod(0o755)
    (home / ".nvm").chmod(0o775)
    assert crewhub.find_program("codex") is None  # every version sits under it
    (home / ".nvm").chmod(0o755)
    # a link is followed by hand and the RESOLVED, validated file is what is returned (and so run); a shell shim is refused from a strict source
    real = program(
        home / ".npm-global" / "lib" / "node_modules" / "@x" / "codex" / "bin", "codex.js"
    )
    real.write_text("#!/usr/bin/env node\nconsole.log(1)\n")
    (home / ".npm-global" / "bin").mkdir(parents=True)
    (home / ".npm-global" / "bin" / "opencode").symlink_to(real)
    assert crewhub.find_program("opencode") == str(real.resolve())
    shim = program(home / ".local" / "share" / "pnpm", "claude")
    shim.write_text('#!/bin/sh\nexec something-else "$@"\n')
    assert crewhub.find_program("claude") is None
    shim.write_text(
        "#!/usr/bin/env -S X=1 sh\n"
    )  # an env shebang with options or assignments is ambiguous: refused
    assert crewhub.find_program("claude") is None
    # a link that leads into a folder others may write is refused, however safe the file looks (the canonical path is checked once, as a whole)
    loose = home / "loose"
    program(loose, "agent")
    loose.chmod(0o777)
    (home / ".npm-global" / "bin" / "viaw").symlink_to(loose / "agent")
    assert crewhub.find_program("viaw") is None
    # the loose places keep their old check
    herdr = program(home / ".local" / "bin", "herdr")
    assert crewhub.find_program("herdr") == str(herdr)
    assert crewhub.find_program("nothing-here") is None and crewhub.find_program("../codex") is None
    assert not any(
        "volta" in d or "asdf" in d for d in crewhub.PROGRAM_DIRS
    )  # their shims are opaque dispatchers: not a source


def test_the_one_setting_is_validated_and_the_pane_path_selects_only_a_node_that_passed(
    bare: tuple[ModuleType, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crewhub, home = bare
    good, writable = tmp_path / "mine", tmp_path / "writable"
    program(good, "opencode")
    writable.mkdir()
    writable.chmod(0o777)
    monkeypatch.setenv(
        "CREWHUB_PROGRAM_DIRS", f"relative/dir:{tmp_path / 'missing'}:{writable}:{good}"
    )
    valid, skipped = crewhub.program_dirs_setting()
    assert (
        valid == [good] and len(skipped) == 3
    )  # a bad entry is skipped and counted, never an error
    note = crewhub._look_program_dirs()
    assert note is not None and note.answer == "skipped" and "3 of the folders" in note.detail
    assert crewhub.find_program("opencode") == str(good / "opencode")
    # a pane that runs codex from nvm also needs the node that runs it: the same folder, once
    nvm_bin = home / ".nvm" / "versions" / "node" / "v22.22.0" / "bin"
    codex, node = program(nvm_bin, "codex"), program(nvm_bin, "node")
    assert crewhub.agent_path_prefix("codex") == [str(nvm_bin)]
    # a node somewhere else, safe, and a node BESIDE codex that others may write: the pane would pick the one beside it (it is first), so the start is refused
    node.chmod(0o775)
    program(home / ".npm-global" / "bin", "node")
    with pytest.raises(crewhub.Answer) as refused:
        crewhub.agent_path_prefix("codex")
    assert refused.value.word == "no_program" and "not safe" in refused.value.detail
    node.unlink()  # no node beside it: the validated one elsewhere is added after the tool's folder
    assert crewhub.agent_path_prefix("codex") == [str(nvm_bin), str(home / ".npm-global" / "bin")]
    monkeypatch.setenv("PATH", f"{codex.parent}{os.pathsep}{os.environ['PATH']}")
    assert crewhub.agent_path_prefix("codex") == []  # already on the PATH: nothing is added


def test_a_colon_in_a_folder_name_is_refused_and_a_space_is_quoted_in_the_export_line(
    bare: tuple[ModuleType, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crewhub, home = bare
    colon = (
        tmp_path / "h:evil"
    )  # a `:` would split the pane's PATH into extra entries, even inside quotes
    colon.mkdir()
    monkeypatch.setenv("HOME", str(colon))
    program(colon / ".npm-global" / "bin", "opencode")
    assert crewhub.find_program("opencode") is None
    herdr = program(
        colon / ".local" / "bin", "herdr"
    )  # a loose place keeps its old check, but never enters a pane PATH
    assert crewhub.find_program("herdr") == str(herdr)
    with pytest.raises(crewhub.Answer) as refused:
        crewhub.agent_path_prefix("herdr")
    assert refused.value.word == "no_program" and "`:`" in refused.value.detail
    spaced = home / "my tools" / "it's $HOME"
    assert (
        crewhub.path_export_line([str(spaced), "/x"])
        == "export PATH='" + str(spaced).replace("'", "'\"'\"'") + ":/x'" + ':"$PATH"'
    )


def test_a_tool_and_a_node_in_a_usual_folder_are_trusted_as_today_even_when_the_folder_is_group_writable(
    bare: tuple[ModuleType, Path],
) -> None:
    crewhub, home = bare
    brew = home / ".local" / "bin"  # stands for /opt/homebrew/bin (root:admin, group-writable)
    program(brew, "claude")
    program(brew, "node")
    brew.chmod(0o775)
    assert crewhub._strict_target(brew / "node") is None  # it would fail the strict rule ...
    assert crewhub.agent_path_prefix("claude") == [str(brew)]  # ... but the start is not refused


def test_the_tailscale_apps_cli_is_named_from_its_plist_and_never_run_or_returned(
    bare: tuple[ModuleType, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-348: with nothing on PATH the doctor's note says the Tailscale app's CLI was FOUND at its fixed path and gives the version from Info.plist (a fake bundle here). The bundled program
    is never run, `find_program` never returns it, and an app that is a link is not named."""
    import plistlib

    crewhub, _home = bare
    app = tmp_path / "Tailscale.app"
    cli = program(app / "Contents" / "MacOS", "Tailscale")
    (app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleShortVersionString": "1.84.2"})
    )
    monkeypatch.setattr(crewhub, "TAILSCALE_APP", str(app))
    ran: list[list[str]] = []
    monkeypatch.setattr(crewhub, "_probe", lambda argv, limit=0: ran.append(argv))
    assert crewhub.find_program("tailscale") is None  # the bundle is not a program folder
    note = crewhub._look_tailscale()
    assert note is not None and str(cli) in note.detail and "1.84.2" in note.detail
    assert "not run" in note.detail and ran == []
    link = tmp_path / "Linked.app"
    link.symlink_to(app)
    monkeypatch.setattr(crewhub, "TAILSCALE_APP", str(link))
    assert crewhub._look_tailscale() is None and ran == []


def _fake_tailscale_app(
    crewhub: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    app = tmp_path / "Tailscale.app"
    program(app / "Contents" / "MacOS", "Tailscale")
    monkeypatch.setattr(crewhub, "TAILSCALE_APP", str(app))
    return app / "Contents" / "Info.plist"


def test_a_fifo_at_the_plist_path_makes_the_version_unknown_and_the_doctor_never_waits(
    bare: tuple[ModuleType, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-366: another admin's process can put a FIFO where Info.plist is (a read would wait for ever). The plist is opened once without blocking and read only when it is a regular file."""
    import threading

    crewhub, _home = bare
    plist = _fake_tailscale_app(crewhub, tmp_path, monkeypatch)
    os.mkfifo(plist)
    answers: list[object] = []
    waiter = threading.Thread(target=lambda: answers.append(crewhub._look_tailscale()), daemon=True)
    waiter.start()
    waiter.join(timeout=3)
    assert not waiter.is_alive(), "the doctor waited on a FIFO"
    assert answers and answers[0] is not None and "version unknown" in answers[0].detail


def test_a_too_deeply_nested_plist_makes_the_version_unknown_and_does_not_crash_the_doctor(
    bare: tuple[ModuleType, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CL-366: a binary plist nested deeper than Python parses (RecursionError) is 'version unknown', not a crash."""
    import struct

    crewhub, _home = bare
    plist = _fake_tailscale_app(crewhub, tmp_path, monkeypatch)
    depth = 5000  # array i holds array i+1, the last holds the integer 0
    body = b"bplist00"
    offsets = []
    for i in range(depth):
        offsets.append(len(body))
        body += b"\xa1" + struct.pack(">H", i + 1)
    offsets.append(len(body))
    body += b"\x10\x00"
    table = len(body)
    body += b"".join(struct.pack(">I", o) for o in offsets)
    body += b"\x00" * 5 + bytes([0, 4, 2]) + struct.pack(">QQQ", len(offsets), 0, table)
    plist.write_bytes(body)
    note = crewhub._look_tailscale()
    assert note is not None and "version unknown" in note.detail
