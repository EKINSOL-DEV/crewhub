#!/usr/bin/env python3
"""The release scan (CL-491 road 1): the private-words guard over the EXTRACTED release tarball that is about to be published,
the built web included. Run by the deploy lead on the host where the private word list is, on the very tarball that will be
published, AFTER it is signed (the release job and the hand road both sign before anything is published) and before the
coordinator's GO; the GO quotes its ONE result line. The release job does not run it (it has no list).

    scripts/scan-release.sh <folder>/crewhub-loops-<tag>.tar.gz      (SHA256SUMS and SHA256SUMS.minisig beside it, as the updater wants them)
    scripts/scan_release.py --self-test

THE ONE INVARIANT (the guard's): no word of the list and no text of a matching line ever reaches the output, a log, the release
folder or the repository. It prints only fixed sentences, paths (cut where a path holds a word), line numbers, counts, the
tarball's file name (refused if it holds a word), its commit and its sha256. The result line with "N finds" is printed ONLY when
EVERY regular file of that tarball was read and searched against the whole list. The threat model is honest mistakes, not hostile
code: a word that slipped into a shipped file, a scan of a tarball that is not the one published, a damaged tarball.

What it does, in ONE process, in this order; the first failure stops it with its own fixed sentence and exit 2:
1. the private word list is read (`check_private_words.read_list`): missing, empty or unreadable is a refusal, never skipped;
2. the tarball's name must be `crewhub-loops-<tag>.tar.gz` and must not hold a listed word;
3. the public key is the one IN THIS CHECKOUT (`signing/minisign.pub`, the pinned release key); the three assets are copied into a
   new private temporary folder (its real path, resolved once) and verified by the UPDATER's own road,
   `service_extract.verify_assets`: minisign verifies SHA256SUMS with that key, and the tarball copy's sha256 (computed while it
   was copied) must be the one SHA256SUMS lists. Its refusal sentences are fixed (they name no member). From here on only the copy
   is used: the scanned bytes ARE the verified bytes;
4. an independent second look at the copy: the members read normally and the members read past any odd block (`ignore_zeros`)
   must be the same, and only zero blocks may follow the last member. A damaged tarball (whose hidden members `tar` would still
   unpack) is refused;
5. the copy is checked and extracted by the updater's own road, `service_extract.extract_release` (its member rules: the
   tarball's own lists, no link, no special file, no set-id bit, only allowed top-level names, the required members, the plain
   name rule; those refuse BEFORE it writes; a malformed RELEASE, a RELEASE that names another tag, or a write error refuse AFTER
   files were written, all inside the temporary folder). Its refusal TEXT is never printed (it can name a member);
6. the guard's release mode (`check_private_words.run_release`) searches EVERY extracted file; the number of files it searched must
   equal the number of regular members of the tarball;
7. ONE result line, fixed words, all the GO needs:
   `release scan: <file name> commit <40 hex> sha256 <64 hex> signature verified: <F> files searched, <N> finds`
   Exit 0 only with 0 finds, 1 with a find.

Where it writes: only inside the temporary folder (`$TMPDIR` or /tmp, `crewhub-release-scan-*`), removed by Python when the scan
ends, also after a refusal or an error. If the process is KILLED, that folder stays: it holds the assets' copies and the
extracted tree; remove it by its literal path. Standard library plus the repository's own `clients/` modules.
"""

import gzip
import hashlib
import io
import re
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "clients")]

import check_private_words as guard  # noqa: E402
import service_extract  # noqa: E402
import service_fs  # noqa: E402

TARBALL_RE = re.compile(r"crewhub-loops-(v?[0-9][A-Za-z0-9._-]{0,40})\.tar\.gz")
PUBKEY = HERE.parent / "signing" / "minisign.pub"

NOT_A_TARBALL = "release scan refused: the file is not a release tarball (crewhub-loops-<tag>.tar.gz)"
NAME_HOLDS_WORD = "release scan refused: the tarball's file name holds a listed word"
NO_KEY = "release scan refused: this checkout's signing/minisign.pub cannot be read"
DAMAGED = "release scan refused: the tarball is damaged (members after an odd block, or data after its end)"
MEMBER_REFUSED = "release scan refused: the updater's member rules refuse the tarball (a member, the lists or RELEASE)"
NOT_ALL_SEARCHED = "release scan refused: the files searched are not every regular member of the tarball"
FAILED = "release scan refused: the scan failed"


def _real_minisign() -> str | None:
    import os

    for path in service_extract.minisign_candidates(sys.platform):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def second_look(tarball: Path) -> int | None:
    """The number of regular members, or None when the tarball is damaged: Python's tarfile ends the archive at the first odd header
    without an error, so the members it reads are compared with a read that goes past odd blocks, and what follows the last member
    must be zero blocks only."""
    try:
        with tarfile.open(tarball, "r:gz") as tar:
            normal = [(m.name, m.isfile()) for m in tar]
            end = tar.offset
        with tarfile.open(tarball, "r:gz", ignore_zeros=True) as tar:
            wide = [(m.name, m.isfile()) for m in tar]
        with gzip.open(tarball) as stream:
            stream.seek(end)
            while chunk := stream.read(1 << 20):
                if chunk.strip(bytes(1)):
                    return None
    except (OSError, EOFError, tarfile.TarError):
        return None
    if normal != wide:
        return None
    return sum(1 for _name, is_file in normal if is_file)


def scan(
    tarball: Path, list_path: Path, out: TextIO, *, pubkey_path: Path = PUBKEY, run: Callable[..., Any] = subprocess.run,
    which_minisign: Callable[[], str | None] = _real_minisign,
) -> int:  # fmt: skip
    """0 clean, 1 a find, 2 a refusal; what it prints is described in the module's docstring."""
    try:
        entries = guard.read_list(list_path)
    except guard.Refused as refused:
        print(refused.args[0], file=out)
        return 2
    if not entries:
        print(guard.RELEASE_NO_LIST, file=out)
        return 2
    rx = guard.matcher(entries)
    assert rx is not None
    name = tarball.name
    m = TARBALL_RE.fullmatch(name)
    if m is None:
        print(NOT_A_TARBALL, file=out)
        return 2
    if rx.search(name):
        print(NAME_HOLDS_WORD, file=out)
        return 2
    tag = m.group(1)
    try:
        pubkey = pubkey_path.read_text().strip()
    except (OSError, UnicodeDecodeError):
        print(NO_KEY, file=out)
        return 2
    with tempfile.TemporaryDirectory(prefix="crewhub-release-scan-") as tmp:
        home = Path(tmp).resolve()  # a temporary root reached through a link (a Mac's /var): the no-follow walk needs the real path
        fs = service_fs.RealFs(home)
        work, dest = home / "assets", home / "release"
        fs.mkdir(work, 0o700)
        try:
            copy = service_extract.verify_assets(fs, run, tarball.absolute(), work, pubkey, which_minisign)
        except service_extract.AssetsRefused as refused:
            print(f"release scan refused: {refused}", file=out)  # verify_assets' sentences are fixed: none names a member
            return 2
        with fs.open_read(copy) as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        regular = second_look(copy)
        if regular is None:
            print(DAMAGED, file=out)
            return 2
        fs.mkdir(dest, 0o700)
        try:
            _version, commit = service_extract.extract_release(fs, copy, dest, tag)
        except service_extract.AssetsRefused:
            print(MEMBER_REFUSED, file=out)
            return 2
        status, count, searched = guard.run_release(dest, list_path, out)
    if status == 2:
        return 2
    if searched != regular:
        print(NOT_ALL_SEARCHED, file=out)
        return 2
    print(f"release scan: {name} commit {commit} sha256 {digest} signature verified: {searched} files searched, {count} finds", file=out)
    return 1 if count else 0


# -- the self-test: tarballs, a list, a key and a minisign stand-in made at run time; the real list is never read --------------


def self_test() -> int:
    import json
    import os
    import secrets
    from types import SimpleNamespace

    word = "zq" + secrets.token_hex(5)  # made here, never written to the repository
    commit = "0" * 40
    lists = {
        "REQUIRED": ["RELEASE", "install.sh"],
        "ALLOWED_ROOTS": ["RELEASE", "install.sh", "scripts", "apps"],
        "MAX_MEMBERS": 1000,
        "MAX_BYTES": 10_000_000,
    }
    nul = bytes(1)
    cases: list[str] = []

    def bound(pubkey: str, sums: bytes) -> bytes:
        """The stand-in's signature: BOUND to the key and to the exact bytes of SHA256SUMS (a digest, not cryptography)."""
        return hashlib.sha256(pubkey.encode() + bytes(1) + sums).hexdigest().encode()

    def fake_minisign(args: list[str], **_kwargs: Any) -> SimpleNamespace:
        """Stands for `minisign -V -m SHA256SUMS -x SHA256SUMS.minisig -P <key>`, exactly as verify_assets calls it: it verifies only a
        signature bound to THAT key and THOSE SHA256SUMS bytes."""
        sums = Path(args[args.index("-m") + 1]).read_bytes()
        signature = Path(args[args.index("-x") + 1]).read_bytes()
        ok = signature == bound(args[args.index("-P") + 1], sums)
        return SimpleNamespace(returncode=0 if ok else 1, stdout="", stderr="")

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        listed, empty, key = base / "words.txt", base / "empty.txt", base / "key.pub"
        listed.write_bytes(f"{word}\n".encode())
        empty.write_bytes(b"# only a comment\n")
        pubkey = "RW" + "A" * 54
        key.write_text(pubkey + "\n")
        temp_root = base / "temp-root"
        temp_root.mkdir()
        (base / "temp-link").symlink_to(temp_root)

        def member(rel: str, data: bytes) -> bytes:
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            return info.tobuf(tarfile.USTAR_FORMAT) + data + nul * (-len(data) % 512)

        def make(folder: str, members: dict[str, bytes], *, tag: str = "v0.0.1", link: bool = False, damaged: bytes = b"",
                 sums: str | None = None, sign: str = "bound", signer: Callable[[Path, Path], None] | None = None) -> Path:  # fmt: skip
            out = base / folder
            out.mkdir()
            files = {
                "RELEASE": f"version={tag}\ncommit={commit}\ndate=2026-11-16T00:00:00Z\n".encode(),
                "install.sh": b"#!/bin/sh\n",
                "scripts/release-members.json": json.dumps(lists).encode(),
                **members,
            }
            raw = b"".join(member(rel, data) for rel, data in files.items())
            if link:
                info = tarfile.TarInfo("apps/link")
                info.type = tarfile.SYMTYPE
                info.linkname = "RELEASE"
                raw += info.tobuf(tarfile.USTAR_FORMAT)
            raw += damaged + nul * 1024
            tarball = out / f"crewhub-loops-{tag}.tar.gz"
            tarball.write_bytes(gzip.compress(raw, mtime=0))
            digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
            (out / "SHA256SUMS").write_text(sums if sums is not None else f"{digest}  {tarball.name}\n")
            if signer is not None:  # the real minisign (below)
                signer(out / "SHA256SUMS", out / "SHA256SUMS.minisig")
            elif sign == "bound":
                (out / "SHA256SUMS.minisig").write_bytes(bound(pubkey, (out / "SHA256SUMS").read_bytes()))
            elif sign == "other":  # a signature made for ANOTHER SHA256SUMS (one more line)
                other = (out / "SHA256SUMS").read_bytes() + b"0" * 64 + b"  crewhub-loops-v9.tar.gz\n"
                (out / "SHA256SUMS.minisig").write_bytes(bound(pubkey, other))
            # sign == "none": no signature file at all
            return tarball

        def check(case: str, ok: bool, output: str) -> None:
            if not ok or word.casefold() in output.casefold():
                cases.append(case)

        def run(tarball: Path, list_path: Path = listed) -> tuple[int, str]:
            buffer = io.StringIO()
            try:
                rc = scan(tarball, list_path, buffer, pubkey_path=key, run=fake_minisign, which_minisign=lambda: "/x/minisign")
            except Exception as error:  # noqa: BLE001 - a case that raises FAILS (its class only, never its text)
                return 99, f"raised {type(error).__name__}"
            return rc, buffer.getvalue()

        saved = tempfile.tempdir
        tempfile.tempdir = str(base / "temp-link")  # every scan's temporary folder is made through a LINKED root, and must be gone after
        try:
            tarball = make("clean", {"apps/web/dist/index.html": b"<p>plain</p>\n", "apps/web/dist/icon.png": nul + b"IHDR" + nul})
            rc, output = run(tarball)
            sha = hashlib.sha256(tarball.read_bytes()).hexdigest()
            want = f"release scan: {tarball.name} commit {commit} sha256 {sha} signature verified: 5 files searched, 0 finds"
            check("a clean tarball through a linked temporary root: the full result line", rc == 0 and output.strip().splitlines()[-1] == want, output)
            minified = b"!function(){" + b"a" * 4000 + f"'{word}'".encode() + b"}();"
            rc, output = run(make("find", {"apps/web/dist/assets/app.js": minified}))
            check("a find in the built web: path:1, exit 1", rc == 1 and "  apps/web/dist/assets/app.js:1" in output
                  and output.strip().endswith("4 files searched, 1 finds"), output)  # fmt: skip
            rc, output = run(make("binary", {"apps/web/dist/font.woff2": nul + word.encode() + nul}))
            check("a find in a binary file: path:0, exit 1", rc == 1 and f"  apps/web/dist/font.woff2{guard.BINARY_FIND}" in output, output)
            rc, output = run(make("other", {"apps/a.txt": b"plain\n"}, sums="f" * 64 + "  crewhub-loops-v0.0.1.tar.gz\n"))
            check("a tarball whose sha256 differs from SHA256SUMS is refused", rc == 2 and "does not match the signed SHA256SUMS" in output, output)
            rc, output = run(make("unlisted", {"apps/a.txt": b"plain\n"}, sums="f" * 64 + "  crewhub-loops-v9.tar.gz\n"))
            check("a tarball SHA256SUMS does not list is refused", rc == 2 and "does not match the signed SHA256SUMS" in output, output)
            twice = "f" * 64 + "  crewhub-loops-v0.0.1.tar.gz\n"
            rc, output = run(make("twice", {"apps/a.txt": b"plain\n"}, sums=twice + twice))
            check("a name listed twice in SHA256SUMS is refused", rc == 2 and "lists a name twice" in output, output)
            rc, output = run(make("nosig", {"apps/a.txt": b"plain\n"}, sign="none"))
            check("a missing signature file is refused", rc == 2 and "SHA256SUMS.minisig is missing" in output, output)
            rc, output = run(make("othersig", {"apps/a.txt": b"plain\n"}, sign="other"))
            check("a signature made for ANOTHER SHA256SUMS is refused", rc == 2 and "signature of SHA256SUMS does not verify" in output, output)
            tool = _real_minisign()
            if tool is not None:  # the REAL minisign, with a throwaway key made in this temporary folder (never a real key)
                real_dir = base / "real-key"
                real_dir.mkdir()
                pub, sec = real_dir / "k.pub", real_dir / "k.key"
                subprocess.run([tool, "-G", "-W", "-f", "-p", str(pub), "-s", str(sec)], check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
                real_key = real_dir / "key.line"
                real_key.write_text(pub.read_text().splitlines()[1] + "\n")

                def real_sign(sums: Path, signature: Path) -> None:
                    subprocess.run([tool, "-S", "-s", str(sec), "-m", str(sums), "-x", str(signature)], check=True, capture_output=True,
                                   stdin=subprocess.DEVNULL, timeout=60)  # fmt: skip

                def real_other(sums: Path, signature: Path) -> None:
                    other = sums.parent / "OTHER-SUMS"
                    other.write_bytes(sums.read_bytes() + b"0" * 64 + b"  crewhub-loops-v9.tar.gz\n")
                    real_sign(other, signature)

                def run_real(tarball: Path) -> tuple[int, str]:
                    buffer = io.StringIO()
                    try:
                        return scan(tarball, listed, buffer, pubkey_path=real_key), buffer.getvalue()
                    except Exception as error:  # noqa: BLE001 - a case that raises FAILS
                        return 99, f"raised {type(error).__name__}"

                rc, output = run_real(make("real-good", {"apps/a.txt": b"plain\n"}, signer=real_sign))
                check("real minisign: a good signature is accepted", rc == 0 and "signature verified" in output, output)
                rc, output = run_real(make("real-other", {"apps/a.txt": b"plain\n"}, signer=real_other))
                check("real minisign: a signature made for another SHA256SUMS is refused", rc == 2 and "does not verify" in output, output)
                rc, output = run_real(make("real-none", {"apps/a.txt": b"plain\n"}, sign="none"))
                check("real minisign: a missing signature file is refused", rc == 2 and "SHA256SUMS.minisig is missing" in output, output)
            rc, output = run(make("link", {"apps/a.txt": b"plain\n"}, link=True))
            check("a link member is refused by the updater's rules", rc == 2 and output.strip() == MEMBER_REFUSED, output)
            rc, output = run(make("root", {f"{word}/a.txt": b"plain\n"}))
            check("a refused member's NAME is never printed", rc == 2 and output.strip() == MEMBER_REFUSED, output)
            hidden = b"x" * 512 + member("apps/hidden.txt", f"{word}\n".encode())
            rc, output = run(make("damaged", {"apps/a.txt": b"plain\n"}, damaged=hidden))
            check("a damaged tarball (a good member, an odd block, a hidden member) is refused", rc == 2 and output.strip() == DAMAGED, output)
            rc, output = run(make("named", {"apps/a.txt": b"plain\n"}, tag=f"v0.0.1-{word}"))
            check("a tarball whose file name holds a word is refused", rc == 2 and output.strip() == NAME_HOLDS_WORD, output)
            rc, output = run(tarball, base / "absent.txt")
            check("no list is a refusal, never skipped", rc == 2 and output.strip() == guard.RELEASE_NO_LIST, output)
            rc, output = run(tarball, empty)
            check("a list with no entry is the same refusal", rc == 2 and output.strip() == guard.RELEASE_NO_LIST, output)
            (base / "clean" / "release.tar.gz").write_bytes(b"")
            rc, output = run(base / "clean" / "release.tar.gz")
            check("a file that is not a release tarball is refused", rc == 2 and output.strip() == NOT_A_TARBALL, output)
            left = os.listdir(temp_root)
            check("every temporary folder was removed, also after the refusals", left == [], f"{len(left)} left")
        finally:
            tempfile.tempdir = saved
    if cases:
        print(f"release scan: self-test FAILED: {', '.join(cases)}")
        return 1
    real = "the three signature cases also ran with the real minisign and a throwaway key" if _real_minisign() else (
        "minisign not found: the signature cases ran with the bound stand-in only")
    print(f"release scan: self-test ok ({16 + (3 if _real_minisign() else 0)} cases; {real}; the planted word was made at run time and never printed)")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: scan-release.sh <folder>/crewhub-loops-<tag>.tar.gz (SHA256SUMS and SHA256SUMS.minisig beside it) | scan_release.py --self-test")
        return 2
    return scan(Path(argv[0]), guard.LIST, sys.stdout)


if __name__ == "__main__":
    try:
        code = main(sys.argv[1:])
    except Exception:  # noqa: BLE001 - never the text: it could hold a member name or a fragment of a line
        print(FAILED)
        code = 2
    sys.exit(code)
