#!/usr/bin/env python3
"""The keep-rule report for the deploy snapshots (CL-438), a DRY RUN: it only READS.

    snapshot-keep-report.py --snapshots <dir> --milestones <file> --out <file>
                            [--keep-newest 30] [--just-made <name>]

The rule (the coordinator, CL-427), over the folders named `state-<YYYYMMDD>-<HHMMSS>-*` under --snapshots:
  kept       the newest --keep-newest by the stamp in the NAME (never mtime), every manual
             snapshot (`manual-pre-<sha>` or `-pre-<sha>-manual`), every folder named on a line
             of the milestones list, the one --just-made ('' = none), and every other odd name
             (`-post-`, `-pre-import`): "unlisted special"
  candidate  a plain `state-<stamp>-pre-<sha>` that none of that keeps: only a LINE in a report.
Anything else under --snapshots (KEEP-*, aside-*, env.prod*, a link, a file) is outside the
rule: named, never a candidate. The milestones list: strip only the newline, skip empty lines
and `#` lines, every other line is an EXACT folder name; a name that is not a folder there is
reported. A list that is missing, unreadable, not UTF-8 or without a name means "nothing may
go": no candidate is listed at all. Nothing is removed, renamed or moved, ever: the only write
is --out (a temp file beside it, mode 0600, then os.replace). Exit 0 when it reported, 2 for a
bad argument.
"""

import argparse
import contextlib
import os
import re
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

STATE = re.compile(r"^state-(\d{8})-(\d{6})-.+$")
PLAIN = re.compile(r"^state-\d{8}-\d{6}-pre-[0-9a-f]{7,40}$")
MANUAL = re.compile(r"manual-pre-[0-9a-f]{7,40}$|-pre-[0-9a-f]{7,40}-manual$")


def size_of(path: Path) -> int:
    """Bytes under a folder, links not followed; an unreadable corner counts as 0."""
    total = 0
    stack = [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(Path(e.path))
                    else:
                        try:
                            total += e.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
        except OSError:
            pass
    return total


def read_milestones(path: Path) -> tuple[list[str] | None, str]:
    """(names, "") or (None, why): None means the list cannot be trusted."""
    try:
        text = path.read_bytes().decode("utf-8")
    except OSError as e:
        return None, f"{path} is missing or unreadable ({e.__class__.__name__})"
    except UnicodeDecodeError:
        return None, f"{path} is not UTF-8 text"
    names = [ln for ln in text.split("\n") if ln.strip() and not ln.startswith("#")]
    names = [n.rstrip("\r") for n in names]
    if not names:
        return None, f"{path} names no folder"
    return names, ""


def real_stamp(name: str) -> bool:
    """True when the digits in the name are a real date and time (a pattern alone is not enough)."""
    m = STATE.match(name)
    if not m:
        return False
    try:
        datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
    except ValueError:
        return False
    return True


def stamp_text(name: str) -> str:
    m = STATE.match(name)
    if not m:
        return "?"
    d, t = m.groups()
    return f"{d[:4]}-{d[4:6]}-{d[6:]} {t[:2]}:{t[2:4]}"


def gb(n: int) -> str:
    return f"{n / 1e9:.2f} GB"


def mb(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


def report(snap: Path, milestones: Path, out: Path, keep_newest: int, just_made: str) -> list[str]:
    try:
        entries = sorted(os.scandir(snap), key=lambda e: e.name)
    except OSError as e:
        return [f"keep report: no snapshot folder {snap} ({e.__class__.__name__})"]
    states: dict[str, str] = {}  # name -> path of a real folder named state-<stamp>-*
    unreadable: dict[
        str, str
    ] = {}  # state-looking folders whose stamp is not a real date: kept, listed
    outside: list[str] = []
    for e in entries:
        if STATE.match(e.name) and e.is_dir(follow_symlinks=False):
            (states if real_stamp(e.name) else unreadable)[e.name] = e.path
        else:
            outside.append(e.name)
    names, why = read_milestones(milestones)
    listed = set(names or [])
    missing = sorted(n for n in listed if n not in states and n not in unreadable)
    newest = set(sorted(states, key=lambda n: STATE.match(n).groups(), reverse=True)[:keep_newest])  # type: ignore[union-attr]
    kept: dict[str, str] = {}
    cands: list[str] = []
    for n in sorted(unreadable):
        kept[n] = "unreadable name"
    for n in sorted(states):
        if n in newest:
            kept[n] = "newest"
        elif MANUAL.search(n):
            kept[n] = "manual"
        elif n in listed:
            kept[n] = "milestone"
        elif n == just_made:
            kept[n] = "just made"
        elif not PLAIN.match(n):
            kept[n] = "unlisted special"
        else:
            cands.append(n)
    if names is None:
        for n in cands:  # nothing may go: nobody is a candidate
            kept[n] = "list not trusted"
        cands = []
    folders = {**states, **unreadable}
    sizes = {n: size_of(Path(folders[n])) for n in folders}
    total = sum(sizes.values())
    count = lambda r: sum(1 for v in kept.values() if v == r)  # noqa: E731
    cand_bytes = sum(sizes[n] for n in cands)
    lines = [f"keep report (dry run, nothing is removed): {len(folders)} snapshots, {gb(total)}"]
    if names is None:
        lines.append(
            f"keep report: the milestones list {why}: nothing may go, no candidates listed"
        )
    else:
        lines.append(
            f"  kept {len(kept)}: newest {count('newest')}, manual {count('manual')}, "
            f"milestones {count('milestone')}, "
            + (f"unreadable name {count('unreadable name')}, " if unreadable else "")
            + f"unlisted special {count('unlisted special')}"
            + (f", {len(missing)} milestones not found" if missing else "")
        )
        if cands:
            lines.append(
                f"  candidates {len(cands)}, {gb(cand_bytes)}: "
                f"oldest {cands[0]}, newest {cands[-1]}"
            )
        else:
            lines.append("  candidates 0")
    body = [
        f"# keep report {datetime.now(UTC).strftime('%Y-%m-%d %H:%M')} UTC "
        "(dry run: this list removes nothing)",
        f"# rule: newest {keep_newest}, manual, milestones, unlisted special; "
        "the rest of the plain pre-<sha> folders are candidates",
        *lines,
        "",
        "KEPT",
        *[f"{snap / n}  {stamp_text(n)}  {mb(sizes[n])}  {kept[n]}" for n in sorted(kept)],
        "",
        "CANDIDATE",
        *[f"{snap / n}  {stamp_text(n)}  {mb(sizes[n])}" for n in cands],
        "",
        "OUTSIDE THE RULE (never a candidate)",
        *[str(snap / n) for n in outside],
        "",
        "MILESTONES NOT FOUND",
        *missing,
        "",
    ]
    tmp_name = ""
    try:
        # a unique, exclusive temp file beside --out (mkstemp: 0600 from creation)
        fd, tmp_name = tempfile.mkstemp(prefix=out.name + ".", suffix=".tmp", dir=out.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(body))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, out)
    except OSError as e:
        if tmp_name:  # only the file this run made
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
        return [
            *lines[:1],
            f"keep report: could not write {out} ({e.__class__.__name__}): nothing replaced",
        ]
    return [*lines, f"  list: {out} (removal only on the coordinator's word, by exact path)"]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        description="dry-run keep-rule report for the deploy snapshots; removes nothing"
    )
    ap.add_argument("--snapshots", required=True, type=Path)
    ap.add_argument("--milestones", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--keep-newest", type=int, default=30)
    ap.add_argument("--just-made", default="")
    try:
        a = ap.parse_args(argv)
    except SystemExit:
        return 2
    if a.keep_newest < 1:
        print("keep report: --keep-newest must be 1 or more", file=sys.stderr)
        return 2
    try:
        lines = report(a.snapshots, a.milestones, a.out, a.keep_newest, a.just_made)
    except Exception as e:  # never a half report, never a candidate list from a failure
        lines = [f"keep report failed: {e.__class__.__name__}: no candidates listed"]
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
