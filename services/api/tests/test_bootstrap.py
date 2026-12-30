"""Shared release fixtures and checks for parsing printed shell commands."""

import builtins
import io
import os
import re
import shutil
import sys
import tarfile
from functools import cache
from pathlib import Path

import pytest
import release_members
import service_extract

from public_copy import IS_PRIVATE_COPY

ROOT = Path(__file__).resolve().parents[3]


@cache
def real_key() -> str:
    """The repository's public key, read on first use (CL-836: collecting this module reads no file)."""
    return (ROOT / "signing" / "minisign.pub").read_text().strip()


TAG = "v2026.10.30"


def install_sh() -> str:
    return (ROOT / "install.sh").read_text()


@cache
def tar_installer() -> str:
    """Keep the tarball readers testable with a synthetic legacy helper in the public copy."""
    if IS_PRIVATE_COPY or (ROOT / "install.sh").exists():
        return install_sh()
    return synthetic_installer((ROOT / release_members.NAME).read_bytes())


def synthetic_installer(raw: bytes) -> str:
    required, roots, members, size = release_members.parse(raw)
    return (
        "HELPER='\n"
        f"REQUIRED = {required!r}\nALLOWED_ROOTS = {roots!r}\n"
        f"MAX_MEMBERS = {members}\nMAX_BYTES = {size}\n'\n"
    )


@cache
def check_source() -> str:
    text = (ROOT / "scripts/bootstrap.sh").read_text()
    return text.split("<<'PY' || die", 1)[1].split("\n", 1)[1].split("\nPY\n", 1)[0]


@cache
def required_members() -> tuple[str, ...]:
    return service_extract.helper_lists(tar_installer())[0]


def release_tar(
    extra: dict[str, bytes] | None = None,
    drop: tuple[str, ...] = (),
    links: dict[str, str] | None = None,
    version: str = TAG,
    modes: dict[str, int] | None = None,
    hardlinks: dict[str, str] | None = None,
) -> bytes:
    installer = tar_installer()
    files: dict[str, bytes] = {name: b"x\n" for name in required_members()}
    files.update(
        {
            "RELEASE": f"version={version}\ncommit={'a' * 40}\n".encode(),
            "install.sh": installer.encode(),
            "clients/crewhub.py": b"print(1)\n",
        }
    )
    files.update(extra or {})
    for name in drop:
        files.pop(name, None)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode = (
                len(data),
                (modes or {}).get(name, 0o755 if name.endswith(".py") else 0o644),
            )
            tar.addfile(info, io.BytesIO(data))
        for name, target in (hardlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.LNKTYPE, target
            tar.addfile(info)
        for name, target in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return buf.getvalue()


class Fake:
    """What the embedded check wrote: files by path, folders made, and what it printed."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.dirs: list[str] = []
        self.handles: dict[int, str] = {}
        self.code: object = 0
        self.removed: list[str] = []

    def remove_tree(self, path: str) -> None:
        """`shutil.rmtree` on the fake: the folder and everything under it are gone."""
        self.removed.append(path)
        self.files = {p: v for p, v in self.files.items() if not p.startswith(path + "/")}
        self.dirs = [d for d in self.dirs if d != path and not d.startswith(path + "/")]


def run_member_check(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tar_bytes: bytes,
    tag: str = TAG,
    fail_at: str | None = None,
) -> tuple[Fake, str]:
    """Run the check the bootstrap embeds, in this process, on a tarball in memory; files, folders and the RELEASE read are a recording fake.
    `fail_at`: the create of that member fails as a full disk would (ENOSPC), after the members before it were written."""
    source = check_source()
    fake = Fake()
    real_tarfile_open = tarfile.open

    class Writer(io.BytesIO):
        def __init__(self, path: str) -> None:
            super().__init__()
            self.path = path

        def close(self) -> None:
            fake.files[self.path] = self.getvalue()
            super().close()

    def fake_os_open(path: str, flags: int, mode: int = 0o777) -> int:
        if fail_at is not None and path.endswith("/" + fail_at):
            raise OSError(28, "No space left on device", path)
        fd = 100 + len(fake.handles)
        fake.handles[fd] = path
        return fd

    with monkeypatch.context() as patch:
        patch.setattr(
            tarfile,
            "open",
            lambda path, mode: real_tarfile_open(fileobj=io.BytesIO(tar_bytes), mode=mode),
        )
        patch.setattr(os, "mkdir", lambda path, mode=0o777: fake.dirs.append(path))
        patch.setattr(
            os, "makedirs", lambda path, mode=0o777, exist_ok=False: fake.dirs.append(path)
        )
        patch.setattr(os, "open", fake_os_open)
        patch.setattr(os, "fdopen", lambda fd, mode: Writer(fake.handles[fd]))
        patch.setattr(shutil, "rmtree", lambda path, ignore_errors=False: fake.remove_tree(path))
        patch.setattr(
            builtins, "open", lambda path, *a, **k: io.StringIO(fake.files[path].decode())
        )
        patch.setattr(sys, "argv", ["-", "/dl/release.tar.gz", "/work/release", tag])
        try:
            exec(compile(source, "bootstrap-member-check", "exec"), {"__name__": "__main__"})  # noqa: S102
        except SystemExit as stop:
            fake.code = stop.code
    return fake, capsys.readouterr().err


# The card script's ONE check of HOME, as text: a case on the quoted value; `*[!...]*` refuses any other character (a newline, a space, a glob
# character), `/`, `*/..` and `*/../*` refuse the root and a dot-dot part, and only `/?*` (an absolute path) passes.
HOME_CASE = (
    'case "$HOME" in /|*/..|*/../*|*[!A-Za-z0-9._/+-]*) echo "HOME must be an absolute path of the characters A-Z a-z 0-9 . _ / + - (no space, no newline, no glob character), with no .. part and not / alone: refused"; exit 1 ;; '
    '/?*) ;; *) echo "HOME must be an absolute path of the characters A-Z a-z 0-9 . _ / + - (no space, no newline, no glob character), with no .. part and not / alone: refused"; exit 1 ;; esac'
)


def _printed_text_left_out(line: str) -> str:
    """CL-745, NARROW: the text inside an `echo "..."`'s quotes is printed for a person, not run, so a word in it (a look line such as `sudo ls -ld
    <path>`) is not a read. Left out ONLY when that quoted text holds no command substitution (no `$(` and no backquote): a substitution inside
    double quotes IS executed and still counts."""
    return re.sub(
        r'echo "([^"]*)"',
        lambda m: m.group(0) if ("$(" in m.group(1) or "`" in m.group(1)) else 'echo ""',
        line,
    )


def test_only_printed_text_without_a_substitution_is_left_out_of_the_reads() -> None:
    look = 'if [ $X = y ]; then echo "look with: sudo ls -ld /home/chl-accept-1"; fi'
    assert _printed_text_left_out(look) == 'if [ $X = y ]; then echo ""; fi'
    with_sub = (
        'echo "found: $(cat /home/chl-accept-1/x)"'  # executed inside the quotes: still a read
    )
    assert _printed_text_left_out(with_sub) == with_sub
    with_tick = 'echo "found: `cat /home/chl-accept-1/x`"'
    assert _printed_text_left_out(with_tick) == with_tick
    assert re.search(
        r"(^|[\s(`])cat\s", _printed_text_left_out(with_sub)
    )  # still counted as a read
