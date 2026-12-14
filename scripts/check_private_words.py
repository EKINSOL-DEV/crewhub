#!/usr/bin/env python3
"""The private-words guard (check.sh, CL-491 slice A2): no tracked file holds a word of the maintainers' PRIVATE word list (a
person's name, the production host, its tailnet, its home and secrets folders, ...), so that a public copy of this repository
does not either.

    check_private_words.py [--enforce] [--summary | --all] [repo-root]
    check_private_words.py --release <folder>
    check_private_words.py --self-test

THE ONE INVARIANT: no word of the list and no text of a matching line ever reaches this guard's output, a log or the
repository. The threat model is honest mistakes, not hostile code.

- The list is NEVER in the repository. It is read from ONE fixed place, `LIST` below (a file, or a link to the maintainers'
  file; a link is followed). ABSENT means only: nothing at that path, or a link that points to nothing. Then: one line
  `private words: skipped: no private word list` and exit 0 (a contributor without the list is not blocked). Every other
  failure to reach or read it (a folder on the way that cannot be entered, not a file, no permission, not UTF-8): one fixed
  sentence and exit 2, because where the list is set up it must be read.
- The list's format: UTF-8 (a byte-order mark at the start is dropped); one entry per line; a line starting with `#` is a
  comment; blank lines are ignored; spaces around an entry are dropped. An entry is plain ASCII: letters, digits and
  `. _ - / @ + : ~` only (a name, a path, a host label, a mail address); any other character refuses the run (one fixed
  sentence, exit 2), and so does an entry shorter than three characters (it would match far too much). An entry is matched
  LITERALLY (no pattern) and case-insensitively (ASCII), as a whole token: where the entry begins or ends with a letter, a
  digit or `_`, the character just outside it may not be one of those. Nothing about the list is ever printed, not even
  how many entries it holds.
- A find is printed as the PATH and the LINE NUMBER only, never the word and never the line. When a path itself holds a
  word (in a file or folder name, or across folders: an entry may hold `/`), the path is cut before the folder in which
  the first match begins, and printed as `<folder>/ (a name in it holds a listed word)`; the kept folder holds no match.
  Such a file's lines are not scanned on their own: it is one find already.
- Coverage: a tracked file that holds a NUL byte is taken for binary and not scanned (UTF-16 text has NUL bytes: it is
  counted, not read); a file in another 8-bit encoding is read as UTF-8 with replacements, so a word written with letters
  outside ASCII there is missed (the entries are ASCII). Both kinds are COUNTED in the report: `N tracked files could not
  be read`, `N files were skipped as binary` (counts only, no paths). Under `--enforce` a tracked file that cannot be read
  fails the run.
- Report mode (the default, slice A2's first step): the count line, the two coverage lines and the finds (the first 40, or
  every one with `--all`); exit 0. `--summary` prints ONE line only (check.sh uses it until the last step of A2).
  `--enforce` (the last step of A2) makes any find, or an unreadable tracked file, exit 1.
- Release mode (`--release <folder>`, CL-491 road 1; `scripts/scan_release.py` calls it on an EXTRACTED release tarball, which
  is not a git repository): EVERY regular file under the folder is read, whatever git would track or ignore, the built web
  included (a minified one-line file gives `path:1`: the PATH is what a person gets). It refuses, each with its own fixed
  sentence and exit 2: no list (a release scan never skips), a list that cannot be read, a link or a special file anywhere
  in the folder, a file that cannot be read. EVERY regular file is SEARCHED: a text file line by line; a file with a NUL
  byte (an image, a font, a compiled Python file, UTF-16 text) as its raw bytes and as UTF-16, little and big endian, with a
  RAW match (no word boundary on bytes: every occurrence is a find), printed as `path:0 (binary file: a raw match ...)`; the file
  also NAMED (`binary: <path>`); a file whose NAME holds a word is a find by its cut path AND is opened and searched like any
  other. Every find is printed (no limit) and makes the exit 1; a clean folder exits 0. (Report mode is unchanged: a binary
  file is counted, not searched, and a file whose name holds a word is one find, not opened.)
- Every failure prints the error's CLASS name only, never its text (a decode error's text could hold a fragment of a line).
- `--self-test` proves the invariant on a throwaway folder with words it makes at run time (never a word of the real list,
  which it does not read).

Standard library only.
"""

import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

LIST = Path.home() / ".config" / "crewhub-loops" / "private-words.txt"
MIN_ENTRY = 3
SHOWN = 40
ENTRY = re.compile(r"[A-Za-z0-9._\-/@+:~]+")
WORDISH = re.compile(r"[A-Za-z0-9_]")
NAME_HOLDS = " (a name in it holds a listed word)"

SKIPPED = "private words: skipped: no private word list"
UNREADABLE = "private words: the private word list is there but could not be read (a file, readable, UTF-8)"
TOO_SHORT = "private words: the private word list holds an entry shorter than three characters"
NOT_ASCII = (
    "private words: the private word list holds an entry with a character other than"
    " ASCII letters, digits and . _ - / @ + : ~"
)
RELEASE_NO_LIST = "private words: release scan refused: there is no private word list (a release scan never skips)"
RELEASE_LINK = "private words: release scan refused: the folder holds a link or a special file"
RELEASE_UNREADABLE_FILE = "private words: release scan refused: a file of the release could not be read"
RELEASE_NO_FOLDER = "private words: release scan refused: the folder to scan is not a plain folder"


class Refused(Exception):
    """One of this file's fixed sentences: never anything read from the list or a scanned file."""


def _absent(path: Path) -> bool:
    """True only when there is nothing at the path, or a link there points to nothing. A failure on the way (a folder that
    cannot be entered) or any other error is NOT absence: it raises `Refused(UNREADABLE)`."""
    try:
        own = os.lstat(path)  # the link itself, or the file
    except FileNotFoundError:
        return True
    except OSError:
        raise Refused(UNREADABLE) from None
    if stat.S_ISLNK(own.st_mode):
        try:
            os.stat(path)  # its target, through every link
        except FileNotFoundError:
            return True
        except OSError:
            raise Refused(UNREADABLE) from None
    return False


def read_list(path: Path) -> list[str] | None:
    """The entries, or None when there is no list."""
    if _absent(path):
        return None
    try:
        text = path.read_bytes().decode("utf-8-sig")  # a byte-order mark at the start is dropped
    except (OSError, UnicodeDecodeError):
        raise Refused(UNREADABLE) from None
    entries = []
    for line in text.splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#"):
            continue
        if not ENTRY.fullmatch(entry):  # also a stray mark or any letter outside ASCII
            raise Refused(NOT_ASCII)
        if len(entry) < MIN_ENTRY:
            raise Refused(TOO_SHORT)
        entries.append(entry)
    return entries


def matcher(entries: Iterable[str]) -> re.Pattern[str] | None:
    """One pattern for every entry: literal, ASCII case-insensitive, a whole token where its edge is a word character."""
    parts = []
    for entry in sorted({e.lower() for e in entries}, key=len, reverse=True):
        before = r"(?<![A-Za-z0-9_])" if WORDISH.match(entry[0]) else ""
        after = r"(?![A-Za-z0-9_])" if WORDISH.match(entry[-1]) else ""
        parts.append(f"{before}{re.escape(entry)}{after}")
    if not parts:
        return None
    return re.compile("|".join(parts), re.IGNORECASE | re.ASCII)


def shown_path(path: str, rx: re.Pattern[str]) -> tuple[str, bool]:
    """The path as it may be printed. The WHOLE path is judged (an entry may hold `/`): it is cut before the folder in which
    the first match begins, and cut further while the kept part still holds a match."""
    if rx.search(path) is None:
        return path, False
    kept = path
    while (found := rx.search(kept)) is not None:
        kept = kept[: kept.rfind("/", 0, found.start()) + 1]  # "" when the match begins in the first part
    return (kept or "./") + NAME_HOLDS, True


@dataclass
class Report:
    finds: list[str] = field(default_factory=list)
    unreadable: int = 0
    binary: int = 0
    binary_paths: list[str] = field(default_factory=list)  # as they may be printed (cut like any path); release mode names them


BINARY_FIND = ":0 (binary file: a raw match in its bytes or its UTF-16, no word boundary on bytes)"


def raw_matcher(entries: Iterable[str]) -> re.Pattern[str]:
    """Every entry, literal and ASCII case-insensitive, with NO word boundary: for bytes, where there are no words (a marshal marker, a length
    byte or a neighbouring field can be a letter right beside a listed string)."""
    return re.compile("|".join(re.escape(e) for e in sorted({e.lower() for e in entries}, key=len, reverse=True)), re.IGNORECASE | re.ASCII)


def binary_holds(data: bytes, raw: re.Pattern[str]) -> bool:
    """Release mode: a file with a NUL byte is searched too, with the RAW pattern (`raw_matcher`): every occurrence of an entry is a find, no
    boundary test. The entries are ASCII, so the bytes are searched as they are (a latin-1 view, one character per byte) and as UTF-16, little
    and big endian, at both byte offsets (a word written by a UTF-16 tool). A TEXT file keeps the whole-token rule."""
    views = [data.decode("latin-1")]
    for encoding in ("utf-16-le", "utf-16-be"):
        views += [data[offset:].decode(encoding, errors="replace") for offset in (0, 1)]
    return any(raw.search(view) for view in views)


def scan(root: Path, files: Iterable[str], rx: re.Pattern[str], *, raw: re.Pattern[str] | None = None) -> Report:
    """Every find, as `path:line` (or a cut path for a path that holds a word); never a word or a line's text. Report mode skips a file whose
    path holds a word (one find already) and a binary file (counted, not searched). Release mode opens and searches EVERY file: a cut path's
    content too, and a binary file's bytes with the raw pattern `raw` (`binary_holds`; a find there is `path:0`, see BINARY_FIND). Release mode is
    `raw` given."""
    release = raw is not None
    report = Report()
    for path in files:
        shown, cut = shown_path(path, rx)
        if cut:
            if shown not in report.finds:
                report.finds.append(shown)
            if not release:
                continue
        try:
            data = (root / path).read_bytes()
        except OSError:
            report.unreadable += 1
            continue
        if b"\0" in data:
            report.binary += 1
            report.binary_paths.append(shown)
            if raw is not None and binary_holds(data, raw):
                report.finds.append(f"{shown}{BINARY_FIND}")
            continue
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), start=1):
            if rx.search(line):
                report.finds.append(f"{shown}:{number}")
    return report


def tracked(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
    ).stdout
    return [p for p in out.decode("utf-8", errors="replace").split("\0") if p]


def run(
    root: Path, list_path: Path, out: TextIO, *, enforce: bool, every: bool, summary: bool = False,
    files: Callable[[Path], list[str]] = tracked,
) -> int:  # fmt: skip
    try:
        entries = read_list(list_path)
    except Refused as refused:
        print(refused.args[0], file=out)
        return 2
    if entries is None:
        print(SKIPPED, file=out)
        return 0
    rx = matcher(entries)
    report = Report() if rx is None else scan(root, files(root), rx)
    mode = "enforce" if enforce else "report mode, nothing is refused"
    places = {f if f.endswith(NAME_HOLDS) else f.rsplit(":", 1)[0] for f in report.finds}
    head = f"private words ({mode}): {len(report.finds)} finds in {len(places)} places"
    coverage = (
        f"{report.unreadable} tracked files could not be read",
        f"{report.binary} files were skipped as binary",
    )
    if summary:
        print(f"{head}; {coverage[0]}; {coverage[1]}", file=out)
    else:
        print(head, file=out)
        for line in coverage:
            print(f"  {line}", file=out)
        for find in report.finds if every else report.finds[:SHOWN]:
            print(f"  {find}", file=out)
        if not every and len(report.finds) > SHOWN:
            print(f"  ... and {len(report.finds) - SHOWN} more (--all prints every one)", file=out)
    return 1 if enforce and (report.finds or report.unreadable) else 0


def release_files(root: Path) -> list[str]:
    """Every regular file under `root` (a FOLDER, not a git repository), as a relative path; nothing is followed. A link or a special
    file anywhere (a folder that is a link included) refuses the scan: a release holds plain files and folders only."""
    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            raise Refused(RELEASE_NO_FOLDER)
    except OSError:
        raise Refused(RELEASE_NO_FOLDER) from None
    found: list[str] = []

    def refuse(_error: OSError) -> None:
        raise Refused(RELEASE_UNREADABLE_FILE)

    for folder, dirs, files in os.walk(root, followlinks=False, onerror=refuse):
        for name in (*dirs, *files):
            try:
                mode = os.lstat(os.path.join(folder, name)).st_mode
            except OSError:
                raise Refused(RELEASE_UNREADABLE_FILE) from None
            if name in dirs and stat.S_ISDIR(mode):
                continue
            if name in files and stat.S_ISREG(mode):
                found.append(os.path.relpath(os.path.join(folder, name), root).replace(os.sep, "/"))
                continue
            raise Refused(RELEASE_LINK)
    return sorted(found)


def run_release(root: Path, list_path: Path, out: TextIO) -> tuple[int, int, int]:
    """Release mode: (exit status, number of finds, number of files searched). 0 clean, 1 a find, 2 a refusal (one fixed sentence). Prints
    the head line, the coverage, every binary file by its (cut) path and every find; never a word and never a line. EVERY regular file is
    searched: text by line, a binary file as bytes and as UTF-16 (`binary_holds`), a file whose NAME holds a word too."""
    try:
        entries = read_list(list_path)
        if not entries:  # absent, or present with no entry: either way nothing would be checked, and a release scan never skips
            raise Refused(RELEASE_NO_LIST)
        files = release_files(root)
    except Refused as refused:
        print(refused.args[0], file=out)
        return 2, 0, 0
    rx = matcher(entries)
    assert rx is not None  # entries is not empty here
    report = scan(root, files, rx, raw=raw_matcher(entries))
    if report.unreadable:
        print(RELEASE_UNREADABLE_FILE, file=out)
        return 2, 0, 0
    places = {f if f.endswith(NAME_HOLDS) else f.rsplit(":", 1)[0] for f in report.finds}
    print(f"private words (release scan): {len(report.finds)} finds in {len(places)} places", file=out)
    print(f"  {len(files)} files searched, {report.binary} of them binary (searched raw, as bytes and as UTF-16, named below)", file=out)
    for path in report.binary_paths:
        print(f"  binary: {path}", file=out)
    for find in report.finds:
        print(f"  {find}", file=out)
    return (1 if report.finds else 0), len(report.finds), len(files)


# -- the self-test: words made at run time, on a throwaway folder; the real list is never read -------------------------


def self_test() -> int:
    import io

    def made(prefix: str) -> str:
        return prefix + secrets.token_hex(5)  # made here, never written to the repository

    word, other, folder, sub, rooted = made("zq"), made("zr"), made("zs"), made("zt"), made("zu")
    planted = (word, other, folder, sub, rooted)
    cases: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        def put(path: str, data: bytes) -> str:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(data)
            return path

        names = [
            put("src/a.txt", f"plain\nplain\nbeside {word.upper()} beside\n".encode()),  # line 3, another case
            put("src/b.txt", f"{word}x and x{word} and {word}_y\n".encode()),  # only inside longer tokens
            put(f"dir-{word}/c.txt", b"plain\n"),  # a NAME that holds the word
            put(f"arc/{folder}/{sub}/note.txt", f"{word}\n".encode()),  # an entry with a slash, across folders
            put(f"y/x/{rooted}/d.txt", f"{word}\n".encode()),  # an entry that begins with a slash: cut before x/
            put("bin.dat", b"\0" + word.encode()),  # binary (also what UTF-16 text looks like)
            put("many.txt", f"{word}\n".encode() * 41),  # more finds than the report shows
            put("locked.txt", f"{word}\n".encode()),  # a tracked file that cannot be read
        ]
        (root / "locked.txt").chmod(0)
        listed = root / "list" / "words.txt"
        link = root / "list" / "link.txt"
        listed.parent.mkdir()

        def run_with(
            data: bytes | None, *, through_link: bool = False, enforce: bool = False, every: bool = True,
            summary: bool = False,
        ) -> tuple[int, str]:  # fmt: skip
            for p in (listed, link):
                if p.is_symlink() or p.exists():
                    p.unlink()
            if data is not None:
                listed.write_bytes(data)
            if through_link:
                link.symlink_to(listed)
            buffer = io.StringIO()
            rc = run(root, link if through_link else listed, buffer, enforce=enforce, every=every,
                     summary=summary, files=lambda _r: names)  # fmt: skip
            return rc, buffer.getvalue()

        def check(name: str, ok: bool, output: str, listed_now: tuple[str, ...] = planted) -> None:
            """`listed_now`: the words of THAT case's list (a word that is not listed may be printed as part of a path)."""
            if not ok or any(p.casefold() in output.casefold() for p in listed_now):
                cases.append(name)

        good = f"# a comment holding {other}\n\n{word}\n{folder}/{sub}\n/{rooted}\n".encode()
        rc, output = run_with(good)
        check("report: path and line only", rc == 0 and "  src/a.txt:3" in output and "src/b.txt" not in output
              and "  ./ (a name in it holds a listed word)" in output and "beside" not in output
              and "  arc/ (a name in it holds a listed word)" in output and "note.txt" not in output
              and "  y/ (a name in it holds a listed word)" in output and "d.txt" not in output
              and "  1 tracked files could not be read" in output and "  1 files were skipped as binary" in output
              and output.count("  many.txt:") == 41, output)  # fmt: skip
        rc, output = run_with(good, every=False)
        check("report: the first 40 only", rc == 0 and "more (--all prints every one)" in output, output)
        rc, output = run_with(good, summary=True)
        check("summary: one line", rc == 0 and len(output.strip().splitlines()) == 1
              and "1 tracked files could not be read; 1 files were skipped as binary" in output, output)  # fmt: skip
        rc, output = run_with(f"{word}\n".encode(), enforce=True)
        check("enforce: a find exits 1", rc == 1, output, (word,))
        rc, output = run_with(f"{made('zv')}\n".encode(), enforce=True)
        check("enforce: an unreadable tracked file exits 1", rc == 1 and "0 finds" in output, output)
        rc, output = run_with(b"\xef\xbb\xbf" + f"{word}\n".encode(), enforce=True)
        check("a mark at the start is dropped", rc == 1 and "  src/a.txt:3" in output, output, (word,))
        rc, output = run_with(f"{word}\n\xef\xbb\xbf{other}\n".encode("latin-1"))
        check("a stray mark is refused", rc == 2 and output.strip() == NOT_ASCII, output)
        rc, output = run_with(f"{word}\ngro{chr(223)}{other}\n".encode())
        check("a letter outside ASCII is refused", rc == 2 and output.strip() == NOT_ASCII, output)
        rc, output = run_with(f"{word}\nzq\n".encode())
        check("a short entry is refused", rc == 2 and output.strip() == TOO_SHORT, output)
        rc, output = run_with(None)
        check("absent: skipped", rc == 0 and output.strip() == SKIPPED, output)
        rc, output = run_with(None, through_link=True)
        check("a link to nothing: skipped", rc == 0 and output.strip() == SKIPPED, output)
        rc, output = run_with(f"{word}\n".encode(), through_link=True)
        check("a link is followed", rc == 0 and "  src/a.txt:3" in output, output, (word,))
        rc, output = run_with(b"\xff\xfe" + word.encode())
        check("not UTF-8: refused", rc == 2 and output.strip() == UNREADABLE, output)
        listed.unlink()
        listed.mkdir()  # there, but not a file
        buffer = io.StringIO()
        rc = run(root, listed, buffer, enforce=False, every=True, files=lambda _r: names)
        check("not a file: refused", rc == 2 and buffer.getvalue().strip() == UNREADABLE, buffer.getvalue())
        listed.rmdir()
        listed.write_bytes(f"{word}\n".encode())
        listed.parent.chmod(0)  # a folder on the way that cannot be entered
        try:
            buffer = io.StringIO()
            rc = run(root, listed, buffer, enforce=False, every=True, files=lambda _r: names)
        finally:
            listed.parent.chmod(0o700)
            (root / "locked.txt").chmod(0o600)
        check("a folder that cannot be entered: refused", rc == 2 and buffer.getvalue().strip() == UNREADABLE,
              buffer.getvalue())  # fmt: skip

    # release mode (CL-491 road 1): an extracted release, a FOLDER that is not a git repository
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        listed = base / "words.txt"
        listed.write_bytes(f"{word}\n".encode())
        empty = base / "empty.txt"
        empty.write_bytes(b"# only a comment\n")

        def release(files: dict[str, bytes], *, list_path: Path = listed, link: str | None = None, locked: str | None = None,
                    fifo: str | None = None, root: Path | None = None) -> tuple[int, int, str]:  # fmt: skip
            folder = Path(tempfile.mkdtemp(dir=base))
            for rel, data in files.items():
                (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                (folder / rel).write_bytes(data)
            if link is not None:
                (folder / link).symlink_to(folder / next(iter(files)))
            if fifo is not None:
                os.mkfifo(folder / fifo)
            if locked is not None:
                (folder / locked).chmod(0)
            buffer = io.StringIO()
            try:
                rc, count, _files = run_release(root or folder, list_path, buffer)
            finally:
                if locked is not None:
                    (folder / locked).chmod(0o700)
            return rc, count, buffer.getvalue()

        nul = bytes(1)
        minified = b"!function(){var a=1;" + b"x" * 5000 + f";var b='{word}';".encode() + b"y" * 5000 + b"}();"
        rc, count, output = release({"apps/web/dist/assets/app.js": minified, "RELEASE": b"version=v0\n"})
        check("release: a find in a minified one-line web file is path:1", rc == 1 and count == 1
              and "  apps/web/dist/assets/app.js:1" in output, output)  # fmt: skip
        rc, count, output = release({".gitignore": b"ignored.log\n", "ignored.log": f"x\n{word}\n".encode()})
        check("release: a file git would ignore is read all the same", rc == 1 and "  ignored.log:2" in output, output)
        rc, count, output = release({"apps/web/dist/font.woff2": nul + b"glyf" + nul + word.encode() + nul, "a.txt": b"plain\n"})
        check("release: a word in a binary file's bytes is a find, path:0", rc == 1 and count == 1
              and f"  apps/web/dist/font.woff2{BINARY_FIND}" in output and "  binary: apps/web/dist/font.woff2" in output, output)  # fmt: skip
        rc, count, output = release({"notes-utf16.txt": "plain text, then ".encode("utf-16-le") + word.encode("utf-16-le")})
        check("release: a word in UTF-16 text is a find", rc == 1 and f"  notes-utf16.txt{BINARY_FIND}" in output, output)
        rc, count, output = release({"x.pyc": nul + b"/src/" + word.upper().encode() + b"/x.py" + nul})
        check("release: a compiled file holding a path with the word is a find", rc == 1 and count == 1, output)
        rc, count, output = release({"y.pyc": nul + b"N" + word.encode() + b"N" + nul})
        check("release: a word between two LETTER bytes in a binary file is a find (raw, no boundary)", rc == 1 and count == 1
              and f"  y.pyc{BINARY_FIND}" in output, output)  # fmt: skip
        rc, count, output = release({"t.txt": f"plain x{word}y plain\n".encode()})
        check("release: the same word inside a longer word in a TEXT file is no find (whole token)", rc == 0 and count == 0, output)
        rc, count, output = release({"apps/web/dist/icon.png": nul + b"IHDR" + nul * 8 + b"plain bytes" + nul})
        check("release: a clean binary file is searched, named, and no find", rc == 0 and count == 0
              and "1 of them binary" in output and "  binary: apps/web/dist/icon.png" in output, output)  # fmt: skip
        rc, count, output = release({f"dir-{word}/c.txt": b"plain\n"})
        check("release: a path whose name holds a word is cut", rc == 1 and count == 1
              and "  ./ (a name in it holds a listed word)" in output, output)  # fmt: skip
        rc, count, output = release({f"dir-{word}/c.txt": f"one\n{word}\n".encode()})
        check("release: a file whose name holds a word is opened and searched too", rc == 1 and count == 2
              and "  ./ (a name in it holds a listed word):2" in output, output)  # fmt: skip
        rc, count, output = release({"a.txt": b"plain\n", "b/c.txt": b"plain\n"})
        check("release: a clean folder exits 0", rc == 0 and count == 0 and "0 finds in 0 places" in output, output)
        rc, count, output = release({"a.txt": b"plain\n"}, link="b.txt")
        check("release: a link is refused", rc == 2 and output.strip() == RELEASE_LINK, output)
        rc, count, output = release({"a.txt": b"plain\n"}, fifo="pipe")
        check("release: a fifo is refused", rc == 2 and output.strip() == RELEASE_LINK, output)
        rc, count, output = release({"a.txt": b"plain\n"}, root=base / "words.txt")
        check("release: a root that is not a folder is refused", rc == 2 and output.strip() == RELEASE_NO_FOLDER, output)
        rc, count, output = release({"a.txt": b"plain\n", "sub/b.txt": b"plain\n"}, locked="sub")
        check("release: a folder that cannot be listed is a refusal", rc == 2 and output.strip() == RELEASE_UNREADABLE_FILE,
              output)  # fmt: skip
        rc, count, output = release({"a.txt": b"plain\n"}, list_path=base / "absent.txt")
        check("release: no list is a refusal, never skipped", rc == 2 and output.strip() == RELEASE_NO_LIST, output)
        rc, count, output = release({"a.txt": b"plain\n"}, list_path=empty)
        check("release: a list with no entry is the same refusal", rc == 2 and output.strip() == RELEASE_NO_LIST, output)
        rc, count, output = release({"a.txt": b"plain\n", "b.txt": b"plain\n"}, locked="b.txt")
        check("release: a file that cannot be read is a refusal", rc == 2 and output.strip() == RELEASE_UNREADABLE_FILE,
              output)  # fmt: skip
    if cases:
        print(f"private words: self-test FAILED: {', '.join(cases)}")
        return 1
    print("private words: self-test ok (33 cases; the planted words were made at run time and never printed)")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    usage = "usage: check_private_words.py [--enforce] [--summary | --all] [repo-root] | --release <folder> | --self-test"
    if argv[:1] == ["--release"]:
        if len(argv) != 2 or argv[1].startswith("-"):
            print(usage)
            return 2
        return run_release(Path(argv[1]), LIST, sys.stdout)[0]
    flags = {"--enforce", "--all", "--summary"}
    rest = [a for a in argv if a not in flags]
    if len(rest) > 1 or any(a.startswith("-") for a in rest) or {"--all", "--summary"} <= set(argv):
        print(usage)
        return 2
    return run(
        Path(rest[0] if rest else "."), LIST, sys.stdout,
        enforce="--enforce" in argv, every="--all" in argv, summary="--summary" in argv,
    )  # fmt: skip


def _quiet(kind: type[BaseException], _value: BaseException, _tb: object) -> None:
    print(f"private words: failed ({kind.__name__})")


if __name__ == "__main__":
    sys.excepthook = _quiet  # the class only, never the text: it could hold a fragment of a line
    try:
        code = main(sys.argv[1:])
    except Exception as error:  # noqa: BLE001 - the class only, never the text
        print(f"private words: failed ({type(error).__name__})")
        code = 2
    sys.exit(code)
