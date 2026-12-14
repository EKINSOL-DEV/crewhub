#!/usr/bin/env python3
"""Guard: every base image of a Dockerfile is pinned by digest (CL-43 O1b, PLAN §1.5 "Build inputs").

`FROM <image>@sha256:<64 hex>` and `COPY --from=<image>@sha256:<64 hex>`: the tag may stay for the reader, the digest
decides. A stage of the same file (`FROM x AS build`, `COPY --from=build`; names are case-insensitive, as in Docker) and
`scratch` need none.

THIS IS A TRIPWIRE against accidental drift in OUR Dockerfiles, not a Dockerfile parser. So it BANS what it cannot read
with certainty, file-wide, instead of parsing it. Refused anywhere in a file:
  * a byte that is not printable ASCII (or a tab, LF, CR): a BOM, other line separators, lookalike letters;
  * a heredoc (`<<` in an instruction): its body could be taken for instructions;
  * ONBUILD: a trigger is an instruction that runs later;
  * any line continuation (a `\\` or a backtick at the end of a line): write one instruction per line;
  * a `# syntax=` parser directive (BuildKit pulls that frontend image by its mutable tag before it builds);
  * a `RUN --mount` that names an image with `from=` (resolved by tag; our Dockerfiles do not use it);
  * a `# escape=` directive; a `$` in a FROM or in the --from of a COPY/ADD (a build argument can swap the image
    whatever default it has); a FROM that does not read as `FROM [--flag] image [AS name]`.
Which files: every file named `*Dockerfile*` anywhere in the repo (tracked or not ignored, so not node_modules or .git).
Reads files only; asks no registry.

    scripts/check_dockerfile_pins.py [Dockerfile ...]
Exit 0 all pinned, 1 a violation (each printed as `file:line: reason`), 2 usage / unreadable file.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

DIGEST = re.compile(r"@sha256:[0-9a-f]{64}(?![0-9a-zA-Z])")
FROM = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", re.IGNORECASE)
FROM_WORD = re.compile(r"^\s*FROM\b", re.IGNORECASE)
COPY_FROM = re.compile(r"^\s*(?:COPY|ADD)\s+(?:--\S+\s+)*--from=(\S+)", re.IGNORECASE)
ONBUILD = re.compile(r"^\s*ONBUILD\b", re.IGNORECASE)
ESCAPE = re.compile(r"^\s*#\s*escape\s*=", re.IGNORECASE)
SYNTAX = re.compile(r"^\s*#\s*syntax\s*=", re.IGNORECASE)
RUN_MOUNT_FROM = re.compile(r"^\s*RUN\b.*--mount\b.*\bfrom\s*=", re.IGNORECASE)
ALLOWED_BYTES = frozenset(range(0x20, 0x7F)) | {0x09, 0x0A, 0x0D}


def check(data: str | bytes, name: str = "Dockerfile") -> list[str]:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    for offset, byte in enumerate(raw):
        if byte not in ALLOWED_BYTES:
            line = raw[:offset].count(b"\n") + 1
            return [f"{name}:{line}: a byte that is not printable ASCII (a BOM, a line separator, a lookalike letter): refused"]
    problems: list[str] = []
    stages: set[str] = set()
    for number, line in enumerate(raw.decode("ascii").replace("\r\n", "\n").split("\n"), 1):
        body = line.strip()
        if not body:
            continue
        if ESCAPE.match(line):
            problems.append(f"{name}:{number}: a '# escape=' directive is not allowed (it changes how lines are read)")
            continue
        if SYNTAX.match(line):
            problems.append(f"{name}:{number}: a '# syntax=' directive is not allowed (its frontend image is pulled by tag)")
            continue
        if body.startswith("#"):
            continue
        if body.endswith(("\\", "`")):
            problems.append(f"{name}:{number}: no line continuation: write one instruction per line")
            continue
        if "<<" in body:
            problems.append(f"{name}:{number}: no heredoc ('<<') in a Dockerfile checked by this guard")
            continue
        if RUN_MOUNT_FROM.match(line):
            problems.append(f"{name}:{number}: no 'RUN --mount' with from= (an image resolved by tag)")
            continue
        if ONBUILD.match(line):
            problems.append(f"{name}:{number}: ONBUILD is not allowed (a trigger is an instruction that runs later)")
            continue
        if FROM_WORD.match(line):
            match = FROM.match(line)
            if not match:
                problems.append(f"{name}:{number}: this FROM does not read as 'FROM [--flag] image [AS name]': write it that way")
            elif "$" in line:
                problems.append(f"{name}:{number}: no '$' in a FROM line (a build argument can swap the image)")
            else:
                image, alias = match.group(1), match.group(2)
                if image.lower() != "scratch" and image.lower() not in stages and not DIGEST.search(image):
                    problems.append(f"{name}:{number}: base image {image!r} is not pinned by digest (@sha256:<64 hex>)")
                if alias:
                    stages.add(alias.lower())
            continue
        copy = COPY_FROM.match(line)
        if copy:
            ref = copy.group(1)
            if "$" in ref:
                problems.append(f"{name}:{number}: no '$' in COPY --from (a build argument can swap the image)")
            elif ref.lower() not in stages and not ref.isdigit() and not DIGEST.search(ref):
                problems.append(f"{name}:{number}: COPY --from={ref!r} is not a stage and not pinned by digest")
    return problems


def find_dockerfiles(root: Path) -> list[Path]:
    """Every file whose name holds `Dockerfile`, anywhere under `root`: what git lists (tracked, or untracked and not
    ignored), else a walk that skips `.git` and `node_modules`."""
    try:
        listed = subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            capture_output=True, check=True,
        ).stdout.decode("utf-8", "surrogateescape").split("\0")  # fmt: skip
        names = [n for n in listed if n]
    except (OSError, subprocess.CalledProcessError):
        names = []
        for here, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in (".git", "node_modules")]
            names += [str((Path(here) / f).relative_to(root)) for f in files]
    return sorted(root / n for n in names if "Dockerfile" in Path(n).name and (root / n).is_file() and "node_modules" not in Path(n).parts)


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv] or [p.relative_to(Path.cwd()) for p in find_dockerfiles(Path.cwd())]
    if not paths:
        print("no Dockerfile to check", file=sys.stderr)
        return 2
    problems: list[str] = []
    for path in paths:
        try:
            problems += check(path.read_bytes(), str(path))
        except OSError as exc:
            print(f"{path}: {exc.strerror}", file=sys.stderr)
            return 2
    for line in problems:
        print(line)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
