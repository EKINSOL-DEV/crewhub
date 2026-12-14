#!/usr/bin/env python3
"""Which image a change can reach (CL-608 step 2). Standard library only; no docker call, no network, no write.

    python3 -I scripts/image_inputs.py <base> <head>     the paths changed from <base> to <head> (git, read only)
    python3 -I scripts/image_inputs.py --paths           repository paths on stdin, one per line, unquoted
    python3 -I scripts/image_inputs.py --check           parse this checkout's files and run the built-in cases (check.sh)

ANSWER: one line per image of compose.yaml that has a build, in compose's order: `<image>: reached by <the first paths> (<n>
paths)`, `<image>: reached (<file>:<line>: <why it cannot tell>)`, or `<image>: not reached`. When the image list itself cannot be
trusted: one line `every image: reached (<why>)` and exit 2.

THREAT MODEL: an HONEST MISTAKE (a Dockerfile that gains a line, a new folder copied into an image, a .dockerignore line that
changes, a form this script does not know). It does not defend against whoever controls the repository or the operator's
environment.

THE ONE INVARIANT: this script never answers "image X is not reached" for a change that touches a byte X's build can read.
A path it cannot place counts as an input of every image: a rebuild too many is harmless, a skipped rebuild ships old code.

THE READERS ACCEPT ONLY WHAT THEY POSITIVELY RECOGNISE. A line or a form they do not recognise is never skipped: it makes the
image "reached" with the file, the line and the reason, or (when the list of images itself is in doubt) "every image:
reached" with exit 2. In --check either fails the check (exit 1), so check.sh goes red until the form is judged here.
- compose.yaml: top-level keys `name`, `services`, `volumes`, `networks`, `secrets`, `configs`, `x-...`; under `services` a
  service name at indentation 2 with no value, its own keys at exactly 4 (the first line below a service included), a block
  build's keys at exactly 6 (`context`, `dockerfile`, `provenance`, each a plain value); `build: <plain context>` is the short
  form. A merge key, `extends`, a value of a build that is not plain, another indentation, a tab, a second document, a flow
  form for `services` or a service: unreadable (exit 2). Another build key, a variable, a `#` in a build line, a context that is
  not `.`: that image is reached.
- compose.omarchy.yaml (production's overlay, docs/deploy.md): any of the words `build`, `dockerfile`, `dockerfile_inline`,
  `extends`, `include` as a WHOLE WORD anywhere in a line that is not a whole-line comment (a quoted key and a flow mapping too),
  a merge key, or a whole service from an alias: every image reached, exit 2 (an image it would add has no name in compose.yaml).
  ONE exception (CL-491 A2), recognised exactly: under a service of `services:`, a block `build:` at indentation 4 whose ONLY
  child is `args:` at 6, whose children are plain `NAME: value` lines at 8 (a build argument, e.g. the web image's explainer
  link). It reads no file of the build context, and the overlay as a changed path already reaches every image, so it changes
  only whether the overlay is a PROBLEM, never which images a change reaches. Any other shape stays a problem as above.
- the Dockerfile: comment lines are dropped FIRST, then continuations are joined (Docker's order); a `# escape=` or `# syntax=`
  directive (leading whitespace too) is a problem; every instruction word must be one of FROM RUN COPY WORKDIR ENV ARG USER
  EXPOSE CMD ENTRYPOINT LABEL HEALTHCHECK VOLUME STOPSIGNAL SHELL, and a FROM must be there; a line that ends in two or more
  backslashes (an escaped backslash: the end of the instruction or not) is a problem; RUN only with `--mount` of type cache,
  secret, ssh or tmpfs, or a bind `from=` another stage or image, `--network`, `--security`, no heredoc; COPY only with
  `--chown`, `--chmod`, `--link` or `--from`; an empty `from=` (the build context) in either, and a quote, a backslash or a
  variable in any flag, is a problem; a shell-form COPY with a quote or a backslash is a problem (Docker's word processing is
  not judged); sources without a variable, `..`, a backslash, `[`, `]` or `**`.
- .dockerignore: `*` and `?` within one segment, `**` as a whole segment; a negation or any other form: nothing left out.
- In the range form a file git holds as a symbolic link (mode 120000), and on disk a file that is a link, is not read as text:
  compose.yaml, the overlay: exit 2; a Dockerfile or its own ignore file: that image is reached; .dockerignore: nothing left out.

THE RULE IS DERIVED, never a table: a path reaches an image when it lies under one of the image's COPY sources, or is a folder
above one (a submodule's link, a folder that became a file), and .dockerignore does not leave it out. The image's Dockerfile
and `<dockerfile>.dockerignore` reach it; .dockerignore, compose.yaml and compose.omarchy.yaml reach every image. For a range,
the rules of BOTH ends are used, and the changed paths are listed with --no-renames (a move names both its paths).

EXIT: 0 answered; 1 a check failed (--check); 2 unreadable input (wrong arguments, a quoted path or a NUL byte on stdin, git
that cannot list the range, the list of images in doubt: then "every image: reached" is printed).
"""

from __future__ import annotations

import fnmatch
import json
import posixpath
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
COMPOSE, OVERLAY, IGNORE = "compose.yaml", "compose.omarchy.yaml", ".dockerignore"
TOP_KEYS = {"name", "services", "volumes", "networks", "secrets", "configs"}  # and `x-...`
BUILD_KEYS = {"context", "dockerfile", "provenance"}
PLAIN = re.compile(r"[A-Za-z0-9._/@+-]+")  # a build value this script reads as it is
KEY = re.compile(r"(?P<key>[A-Za-z0-9_.-]+):(?:[ ]+(?P<value>.*))?")
INSTRUCTIONS = {"FROM", "RUN", "COPY", "WORKDIR", "ENV", "ARG", "USER", "EXPOSE", "CMD", "ENTRYPOINT", "LABEL", "HEALTHCHECK", "VOLUME", "STOPSIGNAL", "SHELL"}
COPY_FLAGS = ("--chown=", "--chmod=", "--from=")  # and `--link`, `--link=true`, `--link=false` exactly
NOT_IN_A_FLAG = ("\"", "'", "\\", "$")  # a quote, an escape or a variable in a flag: Docker's word processing, not judged here
RUN_FLAGS = ("--mount=", "--network=", "--security=")
OVERLAY_KEYS = re.compile(r"\b(build|dockerfile|dockerfile_inline|extends|include)\b|<<\s*:|^\s{0,2}[A-Za-z0-9_.-]+:\s*\*")  # the words as WHOLE words anywhere (a quoted key too)
OVERLAY_SERVICE = re.compile(r"  ([A-Za-z0-9_.-]+):")  # a service's own line under `services:`, EXACTLY (fullmatch, trailing blanks stripped)
OVERLAY_ARG = re.compile(r"^        ([A-Za-z_][A-Za-z0-9_]*): ([^\s{\[&*!|>'\"#][^#]*)$")  # a plain NAME: value line of `args:`
OVERLAY_WORDS = {"build", "dockerfile", "dockerfile_inline", "extends", "include"}
SHOWN = 3  # the first paths named per reached image
LINK = "(a symbolic link)"  # what a reader returns for a file that is a link (compared by identity): never read as text
BROKEN = "(cannot be read)"  # a file that is there but cannot be read (not UTF-8, a failed git show, no permission): never taken as missing


class Unreadable(Exception):
    """The list of images cannot be trusted: every image reached, exit 2."""


@dataclass
class Image:
    name: str
    dockerfile: str
    sources: list[str] = field(default_factory=list)  # context-relative COPY sources, `*`/`?` within a segment allowed
    problem: str | None = None  # set = fail closed: every path reaches it

    def reaches(self, path: str, ignore: Ignore) -> bool:
        if self.problem is not None or path in (self.dockerfile, self.dockerfile + ".dockerignore"):
            return True
        for source in self.sources:
            if covers(source, path):
                return not ignore.ignores(path)
        return False


@dataclass
class Ignore:
    patterns: list[re.Pattern[str]]
    problem: str | None = None  # set = nothing is left out (only adds inputs: the safe side)

    def ignores(self, path: str) -> bool:
        if self.problem is not None:
            return False
        parts = path.split("/")
        prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]  # a pattern that matches a parent folder leaves out what is in it
        return any(p.fullmatch(x) for p in self.patterns for x in prefixes)


def covers(source: str, path: str) -> bool:
    """A COPY source covers `path` when the path lies under it, or is a folder ABOVE it (a submodule's link, a folder that became a
    file: git names only the shorter path). `.` is the whole context; `*` and `?` match within one segment."""
    if source == ".":
        return True
    want, have = source.split("/"), path.split("/")
    n = min(len(want), len(have))
    return all(fnmatch.fnmatchcase(h, w) for w, h in zip(want[:n], have[:n], strict=True))


# -- compose.yaml ----------------------------------------------------------------------------------------------------------


def builds(text: str, name: str) -> list[tuple[str, str, str | None]]:
    """(service, dockerfile, problem) per service with a build. Only the layout described in the header is followed; any other
    line raises Unreadable (file and line)."""
    out: list[tuple[str, str, str | None]] = []
    section: str | None = None
    seen_services = False
    service: str | None = None
    first_key_seen = False
    key4: str | None = None  # the service key the deeper lines belong to
    build: dict[str, str] | None = None
    build_line = 0
    problems: list[str] = []

    def close() -> None:
        if service is None or build is None:
            return
        problem = "; ".join(problems) or None
        if problem is None and build.get("context") not in (".", "./"):
            problem = f"{name}:{build_line}: the build context of {service} is {build.get('context')!r}, not `.`"
        out.append((service, build.get("dockerfile", "Dockerfile"), problem))

    def bad(number: int, why: str) -> Unreadable:
        return Unreadable(f"{name}:{number}: {why}")

    for number, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue  # a blank or comment-only line holds no key
        indent = len(raw) - len(raw.lstrip(" "))
        if raw[indent:indent + 1] == "\t":
            raise bad(number, "a tab in the indentation")
        if raw.strip() in ("---", "..."):
            raise bad(number, "more than one YAML document")
        content = raw[indent:]
        has_comment = " #" in content
        line = content.split(" #", 1)[0].rstrip()
        m = KEY.fullmatch(line)
        if indent == 0:
            close()
            service, build, key4 = None, None, None
            if not m or not (m.group("key") in TOP_KEYS or m.group("key").startswith("x-")):
                raise bad(number, "a top-level key this script does not follow")
            section = m.group("key")
            if section == "services":
                if m.group("value") or seen_services:
                    raise bad(number, "`services` written in a flow form, or twice")
                seen_services = True
            continue
        if section != "services":
            continue  # inside another top-level block: it reaches a service only through a merge key, extends or a whole-service alias, all refused
        if indent == 2:
            close()
            if not m or m.group("value"):
                raise bad(number, "not a service name alone on its line (a flow form, an alias or a merge)")
            service, build, key4, first_key_seen, problems = m.group("key"), None, None, False, []
            continue
        if service is None:
            raise bad(number, "a line under `services` before the first service")
        if indent == 4:
            first_key_seen = True
            if line.startswith("- ") and key4 not in (None, "build", "build-short"):
                continue  # an item of the previous key's list (an indentless sequence): that key's value, not a key of the service
            if not m:
                raise bad(number, f"a line under {service} that is not a key")
            key4 = m.group("key")
            value = (m.group("value") or "").strip()
            if key4 == "extends":
                raise bad(number, f"{service} takes its keys from elsewhere (`extends`)")
            if key4 == "build":
                if build is not None:
                    raise bad(number, f"a second build for {service}")
                build, build_line = {}, number
                if value:  # the short form: `build: <context>`
                    if has_comment or "$" in value:
                        problems.append(f"{name}:{number}: a variable or a comment in the build of {service}")
                    elif not PLAIN.fullmatch(value.strip("'\"")):
                        raise bad(number, f"the build of {service} is not a plain context (a flow form, an alias or an anchor)")
                    build["context"] = value.strip("'\"")
                    key4 = "build-short"
            continue
        if not first_key_seen:
            raise bad(number, f"the first line below {service} is not at indentation 4")
        if key4 == "build":
            if indent != 6:
                if indent < 6 or not problems:
                    raise bad(number, f"a line in the build of {service} at an indentation this script does not follow")
                continue  # deeper: the value of a build key that already makes the image reached (problems is not empty)
            if not m:
                raise bad(number, f"a line in the build of {service} that is not a key")
            key, value = m.group("key"), (m.group("value") or "").strip()
            if key not in BUILD_KEYS:
                problems.append(f"{name}:{number}: the build of {service} has `{key}` (only context, dockerfile and provenance are judged)")
                continue
            if has_comment or "$" in value:
                problems.append(f"{name}:{number}: a variable or a comment in the build of {service}")
            elif not value or not PLAIN.fullmatch(value.strip("'\"")):
                raise bad(number, f"`{key}` of the build of {service} is not a plain value (empty, a flow form, an alias or an anchor)")
            build[key] = value.strip("'\"")
            continue
        if key4 is None or key4 == "build-short":
            raise bad(number, f"a line under {service} that belongs to no key it can follow")
        # deeper than 4 under a key that is not the build: that key's value (environment, volumes, ...); a build, extends or merge
        # key there is not the service's own, so it cannot change what the image copies
    close()
    return out


# The reasons an overlay build is a problem (CL-491 A2): each refusal names its own, so a self-test row cannot pass for another reason.
R_WORDS = "production's overlay holds the word build, dockerfile, dockerfile_inline, extends or include, a merge key or a whole service from an alias"
R_NOT_SERVICE = "a build that is not under a service of `services:`"
R_NOT_TRACKED = "a build of a service that compose.yaml does not build (a new image this script would not track)"
R_SECOND = "a second build of one service"
R_ONLY_ARGS = "a build whose only child is not `args:`"
R_ARG_LINE = "a line under `args:` that is not a plain NAME: value"
R_NO_ARG = "`args:` with no plain NAME: value line under it"
R_OTHER_KEY = "another key under the build (only `args:` is recognised)"
R_TAB = "a tab in the build form"
R_HEADER = "a build whose service line is not exactly a plain header `  <name>:` (no comment, quote, value or anchor)"
R_DOCUMENT = "a second YAML document (a `---` or `...` line)"
R_COLON = "a value that holds `: ` or ends in `:` (not a plain scalar)"
R_BACKSLASH = "a backslash (an escaped key or value this script cannot read as text)"
R_QUOTED_KEY = "a quoted key (this script reads keys as plain text only)"
R_ODD_INDENT = "an odd indentation between a service header and its build (another mapping, not the service's)"
QUOTED_KEY = re.compile(r"""["'][^"']*["']\s*:(\s|$)""")  # a quoted string followed by a colon: a quoted key, at any level


def overlay_build_args(lines: list[str], built: set[str]) -> tuple[set[int], str | None]:
    """CL-491 A2: the line numbers of the ONE build form production's overlay may hold, or the first problem (file, line, reason).

    THREAT MODEL: an honest mistake (a key added under `build:`, an indentation that moves a line, a list form, a new service, a
    header written another way), not hostile code. THE ONE INVARIANT of this script still holds: it never answers "not reached" for
    a change that can alter an image. The form is a build ARGUMENT of an image compose.yaml ALREADY builds (`built`: the services
    this script enumerated there, the same list its images come from), so: it reads no file of the build context (no COPY source
    changes); it adds no image (a build under any other service would, with compose's default context and Dockerfile, so that is
    a problem); and a change to the overlay as a path already reaches every image (`answer`: `if path in (COMPOSE, OVERLAY,
    IGNORE) or image.reaches(path, ignore)`). So this form changes only whether the overlay is a PROBLEM, never which images a
    change reaches.

    The OWNER of a build block is decided by LOOKING BACK from its `build:` line, never remembered from an earlier line (no state
    that can go stale): the nearest line above it that is not blank or a whole-line comment and is indented 2 or less must be
    EXACTLY `  <name>:` (two blanks, a plain name, a colon, nothing after it: no comment, quote, value or anchor) with the name one
    of `built`; and the nearest top-level line above THAT (indentation 0, not blank or a comment) must be exactly `services:`.

    Recognised exactly, line by line (no YAML parser, no dependency): `    build:` (indentation 4, nothing after it), once per
    service; the NEXT line exactly `      args:`; then one or more lines `        NAME: value` (a plain NAME that is none of the
    overlay's key words; a value that does not start a flow, an anchor, an alias, a tag, a block scalar or a quote, holds no `#`,
    no `: ` and does not end in `:`). The first line after them that is not blank or a whole-line comment must be indented 4 or
    less. NO TAB in the `build:` line, the `args:` line, the argument lines, the lines the look-back passes over, or the blank and
    comment lines between the arguments and the next key. Anything else is a problem, as before."""

    def plain(line: str) -> bool:
        return bool(line.strip()) and not line.lstrip().startswith("#")

    def indent(line: str) -> int:
        return len(line) - len(line.lstrip())

    found: set[int] = set()
    seen: set[str] = set()
    for i, raw in enumerate(lines):
        if raw.rstrip(" \t") != "    build:":
            continue
        number = i + 1
        where = f"{OVERLAY}:{number}"
        if "\t" in raw:
            return found, f"{where}: {R_TAB}"
        h = i - 1  # the look-back: the service line that owns this block
        while h >= 0 and (not plain(lines[h]) or indent(lines[h]) > 2):
            if "\t" in lines[h]:
                return found, f"{OVERLAY}:{h + 1}: {R_TAB}"
            if plain(lines[h]) and indent(lines[h]) % 2:
                return found, f"{OVERLAY}:{h + 1}: {R_ODD_INDENT}"
            h -= 1
        if h < 0 or indent(lines[h]) == 0:
            return found, f"{where}: {R_NOT_SERVICE}"
        header = OVERLAY_SERVICE.fullmatch(lines[h].rstrip(" "))
        if header is None:
            return found, f"{OVERLAY}:{h + 1}: {R_HEADER}"
        t = h - 1  # the top-level line above that header
        while t >= 0 and (not plain(lines[t]) or indent(lines[t]) > 0):
            t -= 1
        if t < 0 or lines[t].rstrip(" ") != "services:":
            return found, f"{where}: {R_NOT_SERVICE}"
        service = header.group(1)
        if service not in built:
            return found, f"{where}: {R_NOT_TRACKED}"
        if service in seen:
            return found, f"{where}: {R_SECOND}"
        seen.add(service)
        if i + 1 >= len(lines) or lines[i + 1].rstrip(" \t") != "      args:":
            return found, f"{where}: {R_ONLY_ARGS}"
        if "\t" in lines[i + 1]:
            return found, f"{OVERLAY}:{number + 1}: {R_TAB}"
        block = [number, number + 1]
        j = i + 2
        while j < len(lines) and (lines[j].startswith("        ") or (lines[j].strip() and "\t" in lines[j][: indent(lines[j])])):
            if "\t" in lines[j]:
                return found, f"{OVERLAY}:{j + 1}: {R_TAB}"
            arg = OVERLAY_ARG.match(lines[j].rstrip(" "))
            if arg is None or arg.group(1) in OVERLAY_WORDS or "<<" in lines[j]:
                return found, f"{OVERLAY}:{j + 1}: {R_ARG_LINE}"
            value = arg.group(2).rstrip(" ")
            if ": " in value or value.endswith(":"):
                return found, f"{OVERLAY}:{j + 1}: {R_COLON}"
            block.append(j + 1)
            j += 1
        if len(block) == 2:
            return found, f"{where}: {R_NO_ARG}"
        k = j
        while k < len(lines) and not plain(lines[k]):
            if "\t" in lines[k]:
                return found, f"{OVERLAY}:{k + 1}: {R_TAB}"
            k += 1
        if k < len(lines) and "\t" in lines[k]:
            return found, f"{OVERLAY}:{k + 1}: {R_TAB}"
        if k < len(lines) and indent(lines[k]) > 4:
            return found, f"{OVERLAY}:{k + 1}: {R_OTHER_KEY}"
        found.update(block)
    return found, None


def overlay_problem(text: str | None, built: set[str]) -> str | None:
    if text is None:
        return None
    if text is LINK or text is BROKEN:
        return f"{OVERLAY}:1: {text.strip('()')}"
    lines = text.splitlines()
    for number, raw in enumerate(lines, 1):
        if raw.rstrip(" \t") in ("---", "...") or raw.startswith(("--- ", "---\t", "... ")):
            return f"{OVERLAY}:{number}: {R_DOCUMENT}"
    args, problem = overlay_build_args(lines, built)
    if problem is not None:
        return problem
    for number, raw in enumerate(lines, 1):
        if raw.lstrip().startswith("#"):
            continue  # a comment line holds no key
        if "\\" in raw:  # #1597 r3: YAML decodes an escape in a double-quoted key or value (a key can spell `build`): never read as text
            return f"{OVERLAY}:{number}: {R_BACKSLASH}"
        if number in args:
            continue  # the lines of the one recognised build form are judged above
        if OVERLAY_KEYS.search(raw):
            return f"{OVERLAY}:{number}: {R_WORDS}"
        if QUOTED_KEY.search(raw):  # #1597 r3: production's overlay holds no quoted key today
            return f"{OVERLAY}:{number}: {R_QUOTED_KEY}"
    return None


# -- the Dockerfile --------------------------------------------------------------------------------------------------------


def copy_sources(text: str, name: str) -> tuple[list[str], str | None]:
    """The context sources of every COPY, or the first problem (file and line) of a form not on the lists in the header."""
    lines = text.splitlines()
    for number, raw in enumerate(lines, 1):
        m = re.match(r"\s*#\s*(escape|syntax)\s*=", raw, re.IGNORECASE)
        if m:
            return [], f"{name}:{number}: a `# {m.group(1).lower()}=` directive (another escape character, or another frontend's forms)"
    kept = [(n, raw) for n, raw in enumerate(lines, 1) if not raw.lstrip().startswith("#")]  # Docker drops comment lines first
    for number, raw in kept:
        if raw.rstrip().endswith(2 * "\\"):
            return [], f"{name}:{number}: a line that ends in an escaped backslash (is it the end of the instruction or a continuation?)"
    instructions: list[tuple[int, str]] = []
    i = 0
    while i < len(kept):
        start, logical = kept[i]
        i += 1
        if not logical.strip():
            continue  # an empty line between instructions holds nothing
        while logical.rstrip().endswith("\\") and i < len(kept):
            following = kept[i][1]
            i += 1
            if not following.strip():
                continue  # an empty line inside a continuation: Docker goes on
            logical = logical.rstrip()[:-1] + " " + following
        instructions.append((start, logical.strip()))
    sources: list[str] = []
    saw_from = False
    for start, instruction in instructions:
        word = instruction.split(None, 1)[0].upper()
        rest = instruction[len(word):].strip()
        where = f"{name}:{start}"
        if word not in INSTRUCTIONS:
            return [], f"{where}: the instruction {word} is not judged"
        if word == "FROM":
            saw_from = True
            continue  # an image or an earlier stage, never the build context
        if word == "RUN":
            if "<<" in rest:
                return [], f"{where}: RUN with a heredoc (its lines are not instructions)"
            while m := re.match(r"(--\S+)\s*", rest):
                flag, rest = m.group(1), rest[m.end():]
                if not flag.startswith(RUN_FLAGS):
                    return [], f"{where}: RUN with {flag} (not judged)"
                if any(c in flag for c in NOT_IN_A_FLAG):
                    return [], f"{where}: a RUN flag with a quote, a backslash or a variable"
                if flag.startswith("--mount="):
                    opts = dict(o.split("=", 1) if "=" in o else (o, "") for o in flag[len("--mount="):].split(","))
                    kind = opts.get("type", "bind")
                    if "from" in opts and not opts["from"]:
                        return [], f"{where}: RUN --mount with an empty from= (the build context)"
                    if kind not in ("bind", "cache", "secret", "ssh", "tmpfs") or (kind == "bind" and "from" not in opts):
                        return [], f"{where}: RUN --mount of type {kind} (it can read the build context)"
            continue  # a RUN sees the image, a cache, a secret, an ssh agent, a tmpfs or another stage: not the build context
        if word != "COPY":
            continue  # WORKDIR ENV ARG USER EXPOSE CMD ENTRYPOINT LABEL HEALTHCHECK VOLUME STOPSIGNAL SHELL read nothing of the build context
        if "<<" in rest:
            return [], f"{where}: COPY from a heredoc"
        flags = []
        while m := re.match(r"(--\S+)\s*", rest):
            flags.append(m.group(1))
            rest = rest[m.end():]
        unknown = [f for f in flags if not (f.startswith(COPY_FLAGS) or f in ("--link", "--link=true", "--link=false"))]
        if unknown:
            return [], f"{where}: COPY with {unknown[0]} (not judged)"
        if any(c in f for f in flags for c in NOT_IN_A_FLAG):
            return [], f"{where}: a COPY flag with a quote, a backslash or a variable"
        if "--from=" in flags:
            return [], f"{where}: COPY with an empty --from= (the build context)"
        if any(f.startswith("--from=") for f in flags):
            continue  # another stage or an image, not the build context (a named context is refused in compose)
        if rest.startswith("["):
            try:
                args = json.loads(rest)
            except ValueError:
                return [], f"{where}: a COPY in the JSON form that does not parse"
            if not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
                return [], f"{where}: a COPY in the JSON form that is not a list of strings"
        else:
            if any(c in rest for c in ("\"", "'", "\\")):
                return [], f"{where}: a COPY in the shell form with a quote or a backslash (Docker's word processing is not judged here)"
            try:
                args = shlex.split(rest, posix=True)
            except ValueError:
                return [], f"{where}: a COPY line that cannot be split"
        if len(args) < 2:
            return [], f"{where}: a COPY without a source and a destination"
        for source in args[:-1]:
            if "$" in source:
                return [], f"{where}: a COPY source with a variable"
            clean = re.sub(r"^(\./|/)+", "", source).rstrip("/") or "."
            if clean != "." and ".." in clean.split("/"):
                return [], f"{where}: a COPY source with `..`"
            if "\\" in clean:
                return [], f"{where}: a COPY source with a backslash"
            if any(c in clean for c in "[]") or "**" in clean:
                return [], f"{where}: a COPY source with `[`, `]` or `**` (Go's match is not judged here)"
            sources.append(posixpath.normpath(clean))
    if not saw_from:
        return [], f"{name}:1: no FROM (not a Dockerfile this script can read)"
    return sources, None


# -- .dockerignore ---------------------------------------------------------------------------------------------------------


def ignore_from(text: str | None) -> Ignore:
    """.dockerignore as anchored patterns (Docker's form: `*` and `?` within one segment, `**` for any number of folders). Any other
    form, and a negation, leave NOTHING out: that only adds inputs, the safe side."""
    if text is None:
        return Ignore([])
    if text is LINK or text is BROKEN:
        return Ignore([], f"{IGNORE}:1: {text.strip('()')}")
    patterns: list[re.Pattern[str]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue  # a blank or comment line holds no pattern
        if line.startswith("!"):
            return Ignore([], f"{IGNORE}:{number}: a negation (`!`)")
        line = re.sub(r"^(\./|/)+", "", line).rstrip("/")
        segments = line.split("/")
        if not line or any(c in line for c in "\\[]") or any(s in ("", ".", "..") or ("**" in s and s != "**") for s in segments):
            return Ignore([], f"{IGNORE}:{number}: a pattern form not implemented")
        regex = ""
        for i, segment in enumerate(segments):
            last = i == len(segments) - 1
            if segment == "**":
                regex += ".*" if last else "(?:[^/]+/)*"
            else:
                regex += re.escape(segment).replace(r"\*", "[^/]*").replace(r"\?", "[^/]") + ("" if last else "/")
        patterns.append(re.compile(regex))
    return Ignore(patterns)


# -- the rules of one tree, and the answer ---------------------------------------------------------------------------------


def rules(read) -> tuple[list[Image], Ignore]:  # noqa: ANN001  (read: path -> text, None when missing, LINK for a link)
    compose = read(COMPOSE)
    if compose is None:
        raise Unreadable(f"{COMPOSE} cannot be read")
    if compose is LINK or compose is BROKEN:
        raise Unreadable(f"{COMPOSE}:1: {compose.strip('()')}")
    found = builds(compose, COMPOSE)
    overlay = overlay_problem(read(OVERLAY), {service for service, _, _ in found})  # the overlay's one build form only for an image built HERE
    if overlay is not None:
        raise Unreadable(overlay)
    images: list[Image] = []
    for service, dockerfile, problem in found:
        image = Image(service, re.sub(r"^\./", "", dockerfile), problem=problem)
        if image.problem is None and read(image.dockerfile + ".dockerignore") is not None:
            image.problem = f"{image.dockerfile}.dockerignore:1: a Dockerfile's own ignore file is not judged"
        if image.problem is None:
            text = read(image.dockerfile)
            if text is None:
                image.problem = f"{image.dockerfile}:1: cannot be read"
            elif text is LINK or text is BROKEN:
                image.problem = f"{image.dockerfile}:1: {text.strip('()')}"
            else:
                image.sources, image.problem = copy_sources(text, image.dockerfile)
        images.append(image)
    if not images:
        raise Unreadable(f"{COMPOSE} has no service with a build this script can find")
    return images, ignore_from(read(IGNORE))


def answer(sides: list[tuple[list[Image], Ignore]], paths: list[str]) -> list[str]:
    names = [i.name for i in sides[-1][0]] + [i.name for i in sides[0][0] if i.name not in {j.name for j in sides[-1][0]}]
    lines = []
    for name in names:
        why: list[str] = []
        hit: list[str] = []
        for images, ignore in sides:
            image = next((i for i in images if i.name == name), None)
            if image is None:
                continue  # the image exists at the other end only: judged by that end's rules
            if image.problem is not None:
                why.append(image.problem)
            for path in paths:
                if path in (COMPOSE, OVERLAY, IGNORE) or image.reaches(path, ignore):
                    if path not in hit:
                        hit.append(path)
            if ignore.problem is not None and any(image.reaches(p, Ignore([])) for p in paths):
                why.append(f"{ignore.problem}: nothing is taken as left out")
        if why and paths:
            lines.append(f"{name}: reached ({'; '.join(dict.fromkeys(why))})")
        elif hit:
            shown = ", ".join(hit[:SHOWN]) + (", ..." if len(hit) > SHOWN else "")
            lines.append(f"{name}: reached by {shown} ({len(hit)} path{'s' if len(hit) != 1 else ''})")
        else:
            lines.append(f"{name}: not reached")  # no changed path, or none under its sources (or above them) and no problem
    return lines


def disk(path: str) -> str | None:
    full = ROOT / path
    if full.is_symlink():
        return LINK
    try:
        return full.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return BROKEN


def at(rev: str):  # noqa: ANN201
    def read(path: str) -> str | None:
        tree = subprocess.run(["git", "-C", str(ROOT), "ls-tree", rev, "--", path], capture_output=True, check=False)  # noqa: S603, S607
        if tree.returncode != 0:
            return BROKEN
        if not tree.stdout:
            return None  # not in that commit
        if tree.stdout.startswith(b"120000 "):
            return LINK
        if not tree.stdout.startswith(b"100"):
            return BROKEN  # a folder or a submodule where a file is named: not read as text
        done = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:{path}"], capture_output=True, check=False)  # noqa: S603, S607
        if done.returncode != 0:
            return BROKEN
        try:
            return done.stdout.decode("utf-8")
        except UnicodeDecodeError:
            return BROKEN
    return read


# -- the built-in cases (--check) ------------------------------------------------------------------------------------------

CASE_COMPOSE = "services:\n  api:\n    build:\n      context: .\n      dockerfile: a.Dockerfile\n      provenance: false\n    user: x\n  web:\n    build:\n      context: .\n      dockerfile: w.Dockerfile\n"
CASE_API = "FROM x AS b\nCOPY --chown=1:1 srv/pyproject.toml srv/uv.lock ./\nCOPY srv/src ./src\nCOPY --from=b /a /b\nCOPY [\"conf\", \"/c\"]\n"
CASE_WEB = "FROM n AS build\nCOPY web/package*.json ./\nCOPY web \\\n  .\nCOPY docs/mcp.md /d\nFROM m\nCOPY --from=build /x /y\n"
CASE_IGNORE = ".git\n**/node_modules\nweb/dist\n.env*\n"
EVERY = {"every image": "unreadable"}
OVERLAY_PLAIN = "services:\n  web:\n    logging: x\n  api:\n    user: y\n"
OVERLAY_ARGS = "services:\n  web:\n    logging: x\n    build:\n      args:\n        VITE_X: ${VITE_X:?set VITE_X in .env.prod}\n  api:\n    user: y\n"
SOL2_COMPOSE = "services:\n  web:\n    build:\n      context: .\n      dockerfile: Dockerfile\n"
WEB = {"api": "not reached", "web": "reached"}
API = {"api": "reached", "web": "not reached"}
NONE = {"api": "not reached", "web": "not reached"}
BOTH = {"api": "reached", "web": "reached"}


def case(files: dict[str, str], paths: list[str]) -> dict[str, str]:
    try:
        lines = answer([rules(files.get)], paths)
    except Unreadable:
        return dict(EVERY)
    return {line.split(":", 1)[0]: ("not reached" if line.endswith("not reached") else "reached") for line in lines}


CASES: list[tuple[str, dict[str, str], list[str], dict[str, str]]] = [
    ("an api source", {}, ["srv/src/m.py"], API),
    ("an api test (not copied)", {}, ["srv/tests/t.py"], NONE),
    ("one file of a folder copied in part", {}, ["srv/pyproject.toml"], API),
    ("the JSON form", {}, ["conf/seed.json"], API),
    ("a glob in a source", {}, ["web/package-lock.json"], WEB),
    ("a doc copied alone", {}, ["docs/mcp.md"], WEB),
    ("another doc", {}, ["docs/other.md"], NONE),
    ("left out by .dockerignore", {}, ["web/node_modules/x/i.js", "web/dist/a.js"], NONE),
    ("the Dockerfile itself", {}, ["w.Dockerfile"], WEB),
    ("compose.yaml", {}, ["compose.yaml"], BOTH),
    (".dockerignore", {}, [".dockerignore"], BOTH),
    ("no path", {}, [], NONE),
    ("ADD fails closed", {"w.Dockerfile": "FROM n\nADD web /w\n"}, ["anything/else"], WEB),
    ("a variable fails closed", {"a.Dockerfile": "FROM x\nARG D\nCOPY $D /x\n"}, ["z"], API),
    ("a context bind fails closed", {"a.Dockerfile": "FROM x\nRUN --mount=type=bind,target=/s make\n"}, ["z"], API),
    ("a new COPY line is seen", {"a.Dockerfile": "FROM x\nCOPY newdir /n\n"}, ["newdir/f"], API),
    ("a negation leaves nothing out", {".dockerignore": "web/dist\n!web/dist/keep\n"}, ["web/dist/a.js"], WEB),
    ("a build arg fails closed", {"compose.yaml": CASE_COMPOSE.replace("      provenance: false\n", "      args:\n        A: 1\n")}, ["z"], API),
    ("another context fails closed", {"compose.yaml": CASE_COMPOSE.replace("context: .\n      dockerfile: w", "context: web\n      dockerfile: w")}, ["z"], WEB),
    ("a comment line inside a continued COPY", {"w.Dockerfile": "FROM n\nCOPY web \\\n# the second source\n  extra /w/\n"}, ["extra/f"], WEB),
    ("a source `web/.`", {"w.Dockerfile": "FROM n\nCOPY web/. /w/\n"}, ["web/x.ts"], WEB),
    ("a Go set in a source fails closed", {"w.Dockerfile": "FROM n\nCOPY conf/[^a].json /c/\n"}, ["z"], WEB),
    ("`**` in a source fails closed", {"w.Dockerfile": "FROM n\nCOPY web/**/x /c/\n"}, ["z"], WEB),
    ("a syntax directive fails closed", {"w.Dockerfile": "# syntax=docker/dockerfile:1\nFROM n\nCOPY web /w\n"}, ["z"], WEB),
    ("a Dockerfile's own ignore file", {"w.Dockerfile.dockerignore": "x\n"}, ["z"], WEB),
    ("a variable in a build value", {"compose.yaml": CASE_COMPOSE.replace("dockerfile: w.Dockerfile", "dockerfile: ${W}")}, ["z"], WEB),
    ("no build found (four-space indentation)", {"compose.yaml": CASE_COMPOSE.replace("  ", "    ")}, ["z"], EVERY),
    ("a merge key", {"compose.yaml": "x-b: &b\n  build: .\n" + CASE_COMPOSE + "  db:\n    <<: *b\n"}, ["z"], EVERY),
    ("extends", {"compose.yaml": CASE_COMPOSE + "  db:\n    extends: web\n"}, ["z"], EVERY),
    ("a whole service from an alias", {"compose.yaml": "x-b: &b\n  build: .\n" + CASE_COMPOSE + "  db: *b\n"}, ["z"], EVERY),
    ("a top-level include", {"compose.yaml": "include:\n  - other.yaml\n" + CASE_COMPOSE}, ["z"], EVERY),
    ("a build in the overlay", {"compose.omarchy.yaml": "services:\n  web:\n    build: .\n"}, ["z"], EVERY),
    ("a plain alias and a flow value in the overlay are harmless", {"compose.omarchy.yaml": "services:\n  api:\n    logging: &l\n      driver: x\n    volumes:\n      - type: bind\n        bind: { create_host_path: false }\n  web:\n    logging: *l\n"}, ["z"], NONE),
    ("a # in a build line fails closed", {"compose.yaml": CASE_COMPOSE.replace("dockerfile: w.Dockerfile", "dockerfile: w.Dockerfile # x")}, ["z"], WEB),
    # The outside review, round 1 (#1496): its seven inputs, in memory
    ("Sol 1: a service's keys deeper than 4", {"compose.yaml": "services:\n  api:\n    build:\n      context: .\n      dockerfile: a.Dockerfile\n  web:\n      build:\n        context: .\n        dockerfile: w.Dockerfile\n"}, ["web/src/example.ts"], EVERY),
    ("Sol 2: a comment ending in a backslash", {"w.Dockerfile": "FROM scratch\n# Copy sources \\\nCOPY payload /payload\n"}, ["payload/file.txt"], WEB),
    ("Sol 3: an escape directive after whitespace", {"w.Dockerfile": "  # escape=`\nFROM scratch\nCOPY web `\n  extra /out/\n"}, ["extra/file.txt"], WEB),
    ("Sol 4: an overlay service in a flow mapping", {"compose.omarchy.yaml": "services:\n  web: {build: {context: ., dockerfile: infra/extra.Dockerfile}}\n"}, ["extra/file.txt"], EVERY),
    ("Sol 5: an overlay adds a service with a build", {"compose.omarchy.yaml": "services:\n  worker:\n    build:\n      context: .\n      dockerfile: infra/worker.Dockerfile\n"}, ["worker/file.txt"], EVERY),
    ("Sol 6: a Dockerfile that is a symbolic link", {"w.Dockerfile": LINK}, ["web/src/example.ts"], WEB),
    ("Sol 7: a submodule's link above a COPY source", {"w.Dockerfile": "FROM scratch\nCOPY vendor/lib/src /src\n"}, ["vendor/lib"], WEB),
    ("an instruction not on the list", {"w.Dockerfile": "FROM n\nMAINTAINER x\n"}, ["z"], WEB),
    ("no FROM", {"w.Dockerfile": "COPY web /w\n"}, ["z"], WEB),
    ("a RUN heredoc", {"w.Dockerfile": "FROM n\nRUN <<EOF\nCOPY nothing /x\nEOF\n"}, ["z"], WEB),
    ("a first line below a service deeper than 4", {"compose.yaml": CASE_COMPOSE.replace("  web:\n    build:", "  web:\n      x: 1\n    build:")}, ["z"], EVERY),
    ("a compose.yaml that is a symbolic link", {"compose.yaml": LINK}, ["z"], EVERY),
    # The outside review, round 2 (#1496): its three inputs, word for word, in memory
    ("outside review r2: a RUN that ends in two backslashes", {"compose.yaml": SOL2_COMPOSE, "Dockerfile": "FROM alpine\nRUN echo \\\\\nCOPY payload /payload\n"}, ["payload"], {"web": "reached"}),
    ("outside review r2: COPY with an empty --from=", {"compose.yaml": SOL2_COMPOSE, "Dockerfile": "FROM alpine\nCOPY --from= payload /payload\n"}, ["payload"], {"web": "reached"}),
    ("outside review r2: a bind mount with an empty from=", {"compose.yaml": SOL2_COMPOSE, "Dockerfile": "FROM alpine\nRUN --mount=type=bind,from=,target=/src cat /src/payload\n"}, ["payload"], {"web": "reached"}),
    ("a variable in --from= (it can be empty)", {"compose.yaml": SOL2_COMPOSE, "Dockerfile": "FROM alpine\nCOPY --from=$STAGE payload /payload\n"}, ["payload"], {"web": "reached"}),
    ("a quoted from= in a mount", {"compose.yaml": SOL2_COMPOSE, "Dockerfile": "FROM alpine\nRUN --mount=type=bind,from=\"\",target=/s ls\n"}, ["payload"], {"web": "reached"}),
    ("a quote in a shell-form COPY", {"compose.yaml": SOL2_COMPOSE, "Dockerfile": "FROM alpine\nCOPY \"pay load\" /p\n"}, ["payload"], {"web": "reached"}),
    ("a COPY flag that only starts like --link", {"compose.yaml": SOL2_COMPOSE, "Dockerfile": "FROM alpine\nCOPY --linkx payload /p\n"}, ["z"], {"web": "reached"}),
    ("a quoted build key in an overlay flow mapping", {"compose.omarchy.yaml": 'services:\n  web: {"build": {"context": ., "dockerfile": infra/extra.Dockerfile}}\n'}, ["extra/file.txt"], EVERY),
    ("a quoted build key in an overlay block", {"compose.omarchy.yaml": 'services:\n  web:\n    "build": .\n'}, ["web/src/x.ts"], EVERY),
    ("an overlay that cannot be read", {"compose.omarchy.yaml": BROKEN}, ["z"], EVERY),
    ("a Dockerfile that cannot be read", {"w.Dockerfile": BROKEN}, ["z"], WEB),
    ("a .dockerignore that cannot be read leaves nothing out", {".dockerignore": BROKEN}, ["web/dist/a.js"], WEB),
    # CL-491 A2: the ONE overlay build form, at the level of the ANSWER (the refused shapes and their reasons: OVERLAY_CASES)
    ("the overlay's args-only build is no problem", {"compose.omarchy.yaml": OVERLAY_ARGS}, ["z"], NONE),
    ("a changed overlay still reaches every image, with the args form", {"compose.omarchy.yaml": OVERLAY_ARGS}, ["compose.omarchy.yaml"], BOTH),
    ("a changed overlay still reaches every image, without it", {"compose.omarchy.yaml": OVERLAY_PLAIN}, ["compose.omarchy.yaml"], BOTH),
    ("two built services each with an args-only build", {"compose.omarchy.yaml": OVERLAY_ARGS.replace("  api:\n    user: y\n", "  api:\n    build:\n      args:\n        B: 2\n")}, ["z"], NONE),
    ("review r1: an args-only build under a NEW service (a new image)", {"compose.omarchy.yaml": "services:\n  worker:\n    build:\n      args:\n        A: 1\n"}, ["worker/file.txt"], EVERY),
    ("an args-only build under a base service with no build", {"compose.yaml": CASE_COMPOSE + "  db:\n    image: x\n", "compose.omarchy.yaml": "services:\n  db:\n    build:\n      args:\n        A: 1\n"}, ["z"], EVERY),
]


# CL-491 A2: each overlay shape and the ONE reason it must be refused for (None: accepted), judged with compose.yaml building api and web.
# A row checks WHICH refusal it got, so it cannot pass for another reason.
BACKSLASH = chr(92)  # one backslash, never written as an escape in this source
ESCAPED_KEY = "services:\n  web:\n    " + '"' + BACKSLASH + "x62" + "uild" + '"' + ":\n      args:\n        A: 1\n"  # YAML decodes the key to `build`
OB = "services:\n  web:\n    build:\n      args:\n"
OVERLAY_CASES: list[tuple[str, str, str | None]] = [
    ("the args-only form", OVERLAY_ARGS, None),
    ("a new service", "services:\n  worker:\n    build:\n      args:\n        A: 1\n", R_NOT_TRACKED),
    ("a base service without a build", "services:\n  db:\n    build:\n      args:\n        A: 1\n", R_NOT_TRACKED),
    ("a context under build", "services:\n  web:\n    build:\n      context: .\n", R_ONLY_ARGS),
    ("a dockerfile after args", OB + "        A: 1\n      dockerfile: x.Dockerfile\n", R_OTHER_KEY),
    ("a target after args", OB + "        A: 1\n      target: t\n", R_OTHER_KEY),
    ("a flow build", "services:\n  web:\n    build: {args: {A: 1}}\n", R_WORDS),
    ("flow-form args", "services:\n  web:\n    build:\n      args: {A: 1}\n", R_ONLY_ARGS),
    ("a quoted build key", 'services:\n  web:\n    "build":\n      args:\n        A: 1\n', R_WORDS),
    ("a quoted args key", 'services:\n  web:\n    build:\n      "args":\n        A: 1\n', R_ONLY_ARGS),
    ("a quoted argument name", OB + '        "A": 1\n', R_ARG_LINE),
    ("an anchored build key", "services:\n  web:\n    build: &b\n      args:\n        A: 1\n", R_WORDS),
    ("a second build of one service", OB + "        A: 1\n    build:\n      args:\n        B: 2\n", R_SECOND),
    ("args as a list", OB + "        - A=1\n", R_ARG_LINE),
    ("a build at the top level", "build:\n  args:\n    A: 1\n", R_WORDS),
    ("a build outside services", "x-b:\n  web:\n    build:\n      args:\n        A: 1\n", R_NOT_SERVICE),
    ("a merge key under args", "x-a: &a\n  A: 1\n" + OB + "        <<: *a\n", R_ARG_LINE),
    ("an argument named like a key word", OB + "        dockerfile: x\n", R_ARG_LINE),
    *[(f"a value starting with {m}", OB + f"        A: {m}x\n", R_ARG_LINE) for m in ("{", "[", "&", "*", "!", "|", ">", "'", '"')],
    ("a value holding a #", OB + "        A: x # c\n", R_ARG_LINE),
    ("an empty value followed by nesting", OB + "        A:\n          B: 1\n", R_ARG_LINE),
    ("an argument line indented deeper", OB + "          A: 1\n", R_ARG_LINE),
    ("args with no argument", OB + "    user: x\n", R_NO_ARG),
    ("a comment between build and args", "services:\n  web:\n    build:\n      # x\n      args:\n        A: 1\n", R_ONLY_ARGS),
    ("a blank line between build and args", "services:\n  web:\n    build:\n\n      args:\n        A: 1\n", R_ONLY_ARGS),
    ("a comment among the arguments", OB + "        A: 1\n        # c\n        B: 2\n", R_ARG_LINE),
    ("a less indented comment among the arguments", OB + "        A: 1\n    # c\n        B: 2\n", R_OTHER_KEY),
    ("a blank line among the arguments", OB + "        A: 1\n\n        B: 2\n", R_OTHER_KEY),
    ("a tab inside a value", OB + "        A: x\ty\n", R_TAB),
    ("a tab as trailing whitespace of a value", OB + "        A: x\t\n", R_TAB),
    ("a tab after build:", "services:\n  web:\n    build:\t\n      args:\n        A: 1\n", R_TAB),
    ("a tab after args:", "services:\n  web:\n    build:\n      args:\t\n        A: 1\n", R_TAB),
    ("a tab in an argument's indentation", OB + "        A: 1\n\t  B: 2\n", R_TAB),
    # review round 2: the owner is found by looking back, never remembered; a second document; a colon in a value; tabs in skipped lines
    ("review r2: a header with an inline comment after a tracked service", "services:\n  web:\n    logging: x\n  worker: # background jobs\n    build:\n      args:\n        A: 1\n", R_HEADER),
    ("review r2: a quoted header after a tracked service", 'services:\n  web:\n    logging: x\n  "worker":\n    build:\n      args:\n        A: 1\n', R_HEADER),
    ("a quoted header of a tracked name", 'services:\n  "web":\n    build:\n      args:\n        A: 1\n', R_HEADER),
    ("an anchored header", "services:\n  web: &w\n    build:\n      args:\n        A: 1\n", R_HEADER),
    ("a header with a value", "services:\n  web: x\n    build:\n      args:\n        A: 1\n", R_HEADER),
    ("a header after another top-level key", "services:\n  api:\n    user: y\nx-more:\n  web:\n    build:\n      args:\n        A: 1\n", R_NOT_SERVICE),
    ("review r2: a document boundary and a second services", OVERLAY_ARGS + "---\nservices:\n  web:\n    build:\n      args:\n        B: 2\n", R_DOCUMENT),
    ("a document end marker", OVERLAY_ARGS + "...\n", R_DOCUMENT),
    ("review r2: a value with a colon and a blank", OB + "        A: x: y\n", R_COLON),
    ("a value ending in a colon", OB + "        A: x:\n", R_COLON),
    ("a tab in a blank line after the arguments", OB + "        A: 1\n\t\n    user: x\n", R_TAB),
    ("a tab in a comment line after the arguments", OB + "        A: 1\n    #\tc\n    user: x\n", R_TAB),
    ("a tab after a tracked header", "services:\n  web:\t\n    build:\n      args:\n        A: 1\n", R_HEADER),
    # review round 3: a YAML escape, a backslash anywhere, a quoted key, an odd indentation between header and build
    ("review r3: a key spelled with a YAML escape", ESCAPED_KEY, R_BACKSLASH),
    ("a backslash in an argument's value", OB + "        A: x" + BACKSLASH + "y\n", R_BACKSLASH),
    ("a double-quoted key", 'services:\n  web:\n    "image": x\n', R_QUOTED_KEY),
    ("a single-quoted key", "services:\n  web:\n    'image': x\n", R_QUOTED_KEY),
    ("review r3: a mapping at indentation 3 between the header and the build", "services:\n  web:\n   x-mid:\n    build:\n      args:\n        A: 1\n", R_ODD_INDENT),
    ("a tab in a line the look-back passes over", "services:\n  web:\n    logging: x\t\n    build:\n      args:\n        A: 1\n", R_TAB),
]

def check() -> int:
    started = time.perf_counter()
    base = {"compose.yaml": CASE_COMPOSE, "a.Dockerfile": CASE_API, "w.Dockerfile": CASE_WEB, ".dockerignore": CASE_IGNORE}
    for name, override, paths, want in CASES:
        got = case({**base, **override}, paths)
        if got != want:
            print(f"image_inputs: the built-in case '{name}' gave {got}, not {want}")
            return 1
    if len(ESCAPED_KEY.split("\n")[2]) != 4 + len('"') + 1 + len("x62uild") + len('":'):
        print("image_inputs: the escaped-key row lost its backslash and letters")
        return 1
    for name, text, reason in OVERLAY_CASES:
        problem = overlay_problem(text, {"api", "web"})
        if (problem is None) != (reason is None) or (reason is not None and not str(problem).endswith(f": {reason}")):
            print(f"image_inputs: the overlay case '{name}' gave {problem!r}, not the reason {reason!r}")
            return 1
    # Only this checkout must have the overlay in private (same marker as tests/public_copy.py).
    # Historical revisions and the built-in cases can legitimately have no overlay.
    if not (ROOT / OVERLAY).exists():
        if (ROOT / "scripts/lead/merge.sh").is_file():
            print(f"image_inputs: missing private repository file {OVERLAY}")
            return 1
        print(f"image_inputs: skipped overlay check because the public copy omits {OVERLAY}")
    try:
        images, ignore = rules(disk)
    except Unreadable as exc:
        print(f"image_inputs: {exc}: a form this script does not judge (every image would be reached): judge it in scripts/image_inputs.py first")
        return 1
    problems = [i.problem for i in images if i.problem] + ([ignore.problem] if ignore.problem else [])
    if problems:
        print(f"image_inputs: {problems[0]}: a form this script does not judge (it answers `reached` wherever that form applies): judge it in scripts/image_inputs.py first")
        return 1
    took = (time.perf_counter() - started) * 1000
    print(f"image_inputs: {len(CASES)} built-in cases and {len(OVERLAY_CASES)} overlay cases pass; " + "; ".join(f"{i.name}: {i.dockerfile}, {len(i.sources)} COPY sources" for i in images) + f"; {len(ignore.patterns)} .dockerignore patterns ({took:.0f} ms)")
    return 0


def main(argv: list[str]) -> int:
    if argv == ["--check"]:
        return check()
    if argv == ["--paths"]:
        data = sys.stdin.buffer.read()
        if b"\0" in data:
            print("image_inputs: the input holds a NUL byte: give git's paths one per line", file=sys.stderr)
            return 2
        try:
            paths = [p for p in data.decode("utf-8").splitlines() if p]
        except UnicodeDecodeError:
            print("image_inputs: the input is not UTF-8", file=sys.stderr)
            return 2
        if any(p.startswith('"') for p in paths):
            print("image_inputs: a path is quoted by git: run git with -c core.quotePath=false", file=sys.stderr)
            return 2
        read_sides = [disk]
    elif len(argv) == 2 and not any(a.startswith("-") for a in argv):
        base, head = argv
        listed = subprocess.run(["git", "-C", str(ROOT), "-c", "core.quotePath=false", "diff", "--no-renames", "--name-only", "-z", base, head], capture_output=True, check=False)  # noqa: S603, S607
        if listed.returncode != 0:
            print(f"image_inputs: git cannot list the paths from {base} to {head}", file=sys.stderr)
            return 2
        paths = [p for p in listed.stdout.decode("utf-8", "surrogateescape").split("\0") if p]
        read_sides = [at(base), at(head)]
    else:
        print(__doc__.split("\n\n", 2)[1], file=sys.stderr)
        return 2
    try:
        sides = [rules(read) for read in read_sides]
    except Unreadable as exc:
        print(f"every image: reached ({exc})")
        return 2
    for line in answer(sides, paths):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
