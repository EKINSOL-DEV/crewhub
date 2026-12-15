#!/usr/bin/env python3
"""Guard for the release tarball's members (CL-536 slice 2). The lists and limits are the INSTALLER's own: this reads `REQUIRED`,
`ALLOWED_ROOTS`, `MAX_MEMBERS` and `MAX_BYTES` out of the helper string of `install.sh` (parsed, not searched: a second assignment of
any of them is refused), so the maker and the installer cannot disagree.

    check_release_members.py --tar TARBALL [--install-sh install.sh]   a MADE tarball, before it is signed
    check_release_members.py --tree                                    the INDEX (git ls-files): every top-level name is in ALLOWED_ROOTS (check.sh)
    check_release_members.py --set                                     the release SET, scripts/release-set.txt (check.sh): see below
    check_release_members.py --pathspecs SET_FILE                      the set as git pathspecs, NUL-separated (the maker's `git archive`)

CL-491 road 1: a release tarball holds only the paths of `scripts/release-set.txt` (an allow-list; its own header says the format).
`--set` refuses that file when: a line cannot be parsed; a line covers no tracked file; a REQUIRED member is not inside the set (the
three the maker writes itself, RELEASE, WEB-BUILT and apps/web/dist/index.html, excepted); a top-level name of the set is not in
ALLOWED_ROOTS; or a file an installed release needs is not inside it, by exactly the forms listed below under FOLLOWED (the units',
the wrappers' and clients/*.py's paths, the imports and paths of shipped Python, the fixed whole folders); the names staging makes
itself (`.venv`, `.venv-ok`, `.tree-sha256`) and the maker's three are excepted.

CL-672: both modes also read `scripts/release-members.json` (the lists' neutral home) with the ONE strict reader (`clients/release_members.py`) and refuse
a difference from the helper; `--tar` reads it from the made tarball itself and requires it.

A tarball is refused (exit 1, one line each) for: a member name that is absolute, has `..`, a backslash or a control character; a
link of any kind; anything that is not a plain file or directory; a set-id or sticky bit; more members or bytes than the installer accepts; a top-level name that is not in the closed
list; a required member that is missing (the built web `apps/web/dist/index.html` and the lock files among them); or a name that
appears twice; and, only when nothing else is wrong, a name that is not already plain or two names that are one path when case is ignored
(CL-672, `release_members.name_problems`). The list is a list, never a pattern.

WHAT `--set` FOLLOWS (and the maker's preflight, the same judgement, `judge`). The threat is an honest mistake, not a hidden import.
FOLLOWED, exactly these forms (each with its row in services/api/tests/test_release_members.py):
  F1  `import a.b` anywhere in a shipped Python file (also inside a function, under TYPE_CHECKING, in a try): the imported module must
      ship (row: `test_no_shipped_file_may_need_an_excluded_one`, the imported conftest.py);
  F2  `from a.b import c`, where `a.b` or `a.b.c` is a module (row: same test, the product module importing test_policy);
  F3  a relative import, `from . import x` or `from .a import b`, resolved against the file's own package (row:
      `test_each_followed_form_without_a_row_elsewhere_is_red`, F3);
  F4  the `__init__.py` of every package above an imported module (row: `test_each_new_rule_of_the_needs_pass_is_red`, the ancestor rule);
  F5  `from pkg import *` from a package with ANY excluded direct submodule (row: same test, the star rule);
  F6  `importlib.import_module(...)` or `__import__(...)` with a constant name given by position or by the keyword `name=` (rows:
      `test_no_shipped_file_may_need_an_excluded_one`, importlib; `test_each_followed_form_without_a_row_elsewhere_is_red`, F6);
  F7  `import_module` bound by `from importlib import import_module as X` (row: `test_each_new_rule_of_the_needs_pass_is_red`);
  F8  `importlib` bound by `import importlib as X`, called as `X.import_module(...)` (row: same test);
  F9  a constant RELATIVE name (".x") for F6-F8, resolved against the file's own package (row: same test, the relative-name rule);
  F10 one string constant (not a docstring, no newline) that resolves, from the file's folder or from the root, to an excluded file or
      to a folder holding only excluded files (row: `test_each_followed_form_without_a_row_elsewhere_is_red`, F10);
  F11 one `/` chain of string constants, likewise (row: `test_no_shipped_file_may_need_an_excluded_one`, the fixtures chain);
  F12 in a wrapper (scripts/wrappers/) or a unit template (infra/service/, infra/windows/): a path-shaped token naming an excluded file or
      folder (rows: `test_each_followed_form_without_a_row_elsewhere_is_red`, F12 in a wrapper; `test_the_unit_and_wrapper_text_rules`);
  F13 every `@XD@/current/...`, `$XD/current/...` or `${XD}/current/...` of a unit template or a wrapper must ship (rows:
      `test_what_a_release_runs_and_builds_with_ships`, a unit; `test_the_unit_and_wrapper_text_rules`, a wrapper);
  F14 every chain of string constants on `release`, `source`, `stage` or `RELEASE_ROOT` in clients/*.py must ship (row:
      `test_each_followed_form_without_a_row_elsewhere_is_red`, F14);
  F15 the nine FIXED folders ship WHOLE: services/api/, clients/, config/, skills/, plugins/, infra/service/, infra/windows/,
      scripts/wrappers/, signing/ (row: `test_what_a_release_runs_and_builds_with_ships`, config/ narrowed);
  F16 the REQUIRED members of install.sh ship (row: `test_each_followed_form_without_a_row_elsewhere_is_red`, F16);
  F17 the root .gitignore ships, the build's boundary (row: `test_what_a_release_runs_and_builds_with_ships`, no .gitignore);
  F18 a shipped Python file (a `.py` name, or a first line that is a python shebang, like scripts/postman-watch) is read for F1-F11, and
      one that cannot be parsed is REFUSED by name (rows: `test_each_followed_form_without_a_row_elsewhere_is_red`, F18;
      `test_the_unit_and_wrapper_text_rules`, the shebang file).
Without a row of their own: the ALLOWED_ROOTS rule, and the comparison of the check's own reading with git's pathspecs (`--set` only,
in check.sh: it runs git).
EVERY OTHER FORM IS NOT FOLLOWED. Examples, each tried once in memory (each stays green):
  1. an import whose module name is built at run time (a variable, a concatenation, an f-string);
  2. `__import__` called under another name, and `import_module` reached through `getattr`;
  3. a path whose excluded part is assembled from pieces (a concatenation, an f-string): only F10 and F11 are seen;
  4. a path inside a docstring, or inside a string that holds a newline;
  5. an import that resolves only through a sys.path entry other than the file's own folder, services/api/src, clients/ and the root;
  6. a file run or loaded by a path built at run time (`runpy`, `exec`, `spec_from_file_location`, a subprocess);
  7. a name in a shipped file that is neither Python (F18) nor a wrapper nor a unit template (YAML, JSON, TOML, Markdown);
  8. in a wrapper or a unit template: a bare file name without a "/", a path assembled with a shell variable, and a run path written
     otherwise than in F13 (e.g. `"$XD"/current/...`);
  9. a file that NO include covers, reached by a chain this check does not follow (`Path(__file__).parents[1] / ...`, `lay.xd /
     "current" / ...`, the API's `config_dir.parent / FILE`): only F13 to F16 keep such files in.
THE NET FOR EVERY FORM NOT FOLLOWED IS THE ACCEPTANCE RUN OF THE BUILT TARBALL (an install and an update on a throwaway machine).
"""

import argparse
import ast
import re
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Same marker as services/api/tests/public_copy.py.
IS_PRIVATE_COPY = (ROOT / "scripts/lead/merge.sh").is_file()
sys.path.insert(0, str(ROOT / "clients"))  # the ONE strict reader of the lists' neutral home (as scripts/prove_service_launch.py imports clients/)

import release_members  # noqa: E402


WATCHED = ("REQUIRED", "ALLOWED_ROOTS", "MAX_MEMBERS", "MAX_BYTES")


def _number(node: ast.expr) -> int:
    """A whole number written as constants joined by `*` (the helper writes `600 * 1024 * 1024`); anything else is refused."""
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        return _number(node.left) * _number(node.right)
    raise SystemExit("check_release_members: a limit in the helper is not a plain number")


def helper_source(install_sh: Path | str, *, name: str | None = None) -> str:
    """The python string `install.sh` runs (`HELPER='...'`): the ONLY place the lists are read from. `install_sh` is a path, or the text itself
    (an installer read out of a tarball, CL-739) with `name` for the sentences."""
    text = install_sh.read_text() if isinstance(install_sh, Path) else install_sh
    if text.count("HELPER='") != 1:
        raise SystemExit(f"check_release_members: {name or install_sh} must hold exactly one HELPER string")
    start = text.index("HELPER='") + len("HELPER='")
    end = text.index("\n'\n", start)
    return text[start:end]


def installer_lists(install_sh: Path | str, *, name: str | None = None) -> tuple[tuple[str, ...], tuple[str, ...], int, int]:
    """(REQUIRED, ALLOWED_ROOTS, MAX_MEMBERS, MAX_BYTES) as the helper assigns them; a watched name assigned twice is refused."""
    tree = ast.parse(helper_source(install_sh, name=name))
    seen: dict[str, ast.expr] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            pairs: list[tuple[ast.expr, ast.expr]] = []
            if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                pairs = list(zip(target.elts, node.value.elts, strict=True))
            else:
                pairs = [(target, node.value)]
            for name, value in pairs:
                if isinstance(name, ast.Name) and name.id in WATCHED:
                    if name.id in seen:
                        raise SystemExit(f"check_release_members: {name.id} is assigned twice in the helper")
                    seen[name.id] = value
    missing = [n for n in WATCHED if n not in seen]
    if missing:
        raise SystemExit("check_release_members: not found in the helper: " + ", ".join(missing))
    lists = []
    for name in ("REQUIRED", "ALLOWED_ROOTS"):
        value = ast.literal_eval(seen[name])
        if not isinstance(value, tuple) or not all(isinstance(v, str) for v in value):
            raise SystemExit(f"check_release_members: {name} is not a list of names")
        lists.append(value)
    return lists[0], lists[1], _number(seen["MAX_MEMBERS"]), _number(seen["MAX_BYTES"])


def tar_problems(
    path: Path, required: tuple[str, ...], roots: tuple[str, ...], max_members: int, max_bytes: int
) -> list[str]:
    problems: list[str] = []
    names: set[str] = set()
    count = total = 0
    with tarfile.open(path, "r:gz") as tar:
        for m in tar:
            count += 1
            total += max(m.size, 0)
            if count > max_members or total > max_bytes:
                return ["too large: more members or bytes than the installer accepts"]
            name = m.name
            parts = name.split("/")
            if name.startswith("/") or ".." in parts or "\\" in name:
                problems.append(f"unsafe name: {name!r}")
                continue
            if any(ord(c) < 32 or ord(c) == 127 for c in name):
                problems.append(f"control character in a name: {name!r}")
                continue
            if m.issym() or m.islnk():
                problems.append(f"a link: {release_members.shown(name)}")
            elif not (m.isfile() or m.isdir()):
                problems.append(f"not a plain file or directory: {release_members.shown(name)}")
            if m.mode & 0o7000:
                problems.append(f"set-id or sticky bit: {release_members.shown(name)}")
            if parts[0] not in roots:
                problems.append(f"unexpected top-level member: {release_members.shown(parts[0])}")
            key = name.rstrip("/")
            if key in names:
                problems.append(f"listed twice: {release_members.shown(key)}")
            names.add(key)
    problems += [f"missing member: {release_members.shown(r)}" for r in required if r not in names]
    return sorted(set(problems))


def tree_problems(roots: tuple[str, ...]) -> list[str]:
    # the INDEX (`git ls-files`), not HEAD: a top-level name that is only staged turns the check red before the commit
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    names = sorted({path.split("/", 1)[0] for path in out if path})
    return [
        f"top-level name {n!r} is not in ALLOWED_ROOTS of {release_members.NAME}: add it there in the same change"
        for n in names
        if n not in roots
    ]


def json_vs_helper(json_lists: tuple, helper_lists: tuple) -> list[str]:  # type: ignore[type-arg]
    """CL-672: `scripts/release-members.json` and install.sh's helper must say the SAME four values (the lists in the same order): one function, for the
    maker (`--tar`) and for `check.sh` (`--tree`)."""
    return [
        f"{name} differs between {release_members.NAME} and install.sh's helper: change both in the same change"
        for name, mine, theirs in zip(release_members.KEYS, json_lists, helper_lists, strict=True)
        if mine != theirs
    ]


def tree_json() -> bytes:
    return (ROOT / release_members.NAME).read_bytes()


INSTALL_SH_MAX_BYTES = 1048576


def tar_install_sh(path: Path) -> str | None:
    """CL-739: the tarball's OWN `install.sh` (its top-level member of exactly that name, a small plain file), or None when it has none."""
    found: str | None = None
    with tarfile.open(path, "r:gz") as tar:
        for m in tar:
            if m.name == "install.sh":
                if found is not None:
                    raise release_members.MembersRefused("the tarball lists install.sh twice")
                if not m.isfile() or m.size > INSTALL_SH_MAX_BYTES:
                    raise release_members.MembersRefused("install.sh in the tarball is not a small plain file")
                handle = tar.extractfile(m)
                assert handle is not None
                found = handle.read().decode("utf-8", "replace")
    return found


def tar_json(path: Path) -> bytes | None:
    """The made tarball's OWN `scripts/release-members.json` (the same source as the tarball), or None when it has none."""
    found: bytes | None = None
    with tarfile.open(path, "r:gz") as tar:
        for m in tar:
            if release_members.check_spelling(m.name):  # under any spelling of its name (the outside review on #1414)
                if found is not None:
                    raise release_members.MembersRefused(f"the tarball lists {release_members.NAME} twice")
                if not m.isfile() or m.size > release_members.MAX_FILE_BYTES:
                    raise release_members.MembersRefused(f"{release_members.NAME} in the tarball is not a small plain file")
                handle = tar.extractfile(m)
                assert handle is not None
                found = handle.read()
    return found


SET_FILE = ROOT / "scripts" / "release-set.txt"
MADE_BY_THE_MAKER = ("RELEASE", "WEB-BUILT", "apps/web/dist/index.html")
MAKER_FOLDER = "apps/web/dist"  # the built web, appended by the maker
MADE_BY_STAGING = (".venv", ".tree-sha256")  # and their siblings: .venv-ok, .venv-ok.tmp, .tree-sha256.tmp
RELEASE_NAMES = ("release", "source", "stage", "RELEASE_ROOT")
SET_LINE = re.compile(r"!?[A-Za-z0-9._-]+(/[A-Za-z0-9._*-]+)*/?")
KIND_COMMENT = re.compile(r"kind: ([a-z-]+)")


def _name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


# CL-491 road 1 (round 1, P1): an exclude drops files from a folder that ships WHOLE (the code loads or lists it), so every exclude
# names its KIND, and every file it drops must be of that kind. A new kind is added here, in a reviewed change; anything else is red.
# CL-491.2 (PR-0, PR-0b): `host-seed` is the seed of the host that develops crewhub (its own agent register, the projects it maps
# them to, its users file, its Linear link settings and its starter feature tickets; every one read from the seed folder, which an
# install names as config/generic, where none of these is): the tests and the design read
# it from the repository as sample data, but no installed release reads it (the service, the desktop app and the host tool all use
# config/generic). It is a CLOSED list of paths, never a pattern: a new file of this kind is added here, in a reviewed change.
HOST_SEED_FILES = (  # CL-491.2 PR-2d: agents.yaml, projects.yaml and users.yaml left the root config/ (the tests' world is a fixture)
    "config/links.yaml",
    "config/seed/features.yaml",
)
EXCLUDE_KINDS = {
    "tests": lambda p: "/tests/" in f"/{p}" or _name(p).startswith("test_") or _name(p) == "conftest.py",
    "fixtures": lambda p: "/fixtures/" in f"/{p}",
    "pytest-config": lambda p: _name(p) in ("pytest.ini", "conftest.py"),
    "host-seed": lambda p: p in HOST_SEED_FILES,
}


def parse_set(text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str, str]], list[str]]:
    """(includes, excludes, problems) of the set file's text: includes as (line number, path); excludes as (line number, pattern, kind).
    An include is a plain path (a folder ends with "/"). An exclude starts with "!", may hold "*" inside one name, and MUST end with the
    comment `# kind: <kind>` (one of EXCLUDE_KINDS)."""
    includes: list[tuple[int, str]] = []
    excludes: list[tuple[int, str, str]] = []
    problems: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line, _, comment = raw.partition("#")
        line = line.strip()
        if not line:
            continue
        if not SET_LINE.fullmatch(line) or ".." in line.split("/") or ("*" in line and not line.startswith("!")):
            problems.append(f"{SET_FILE.name}:{number}: not a plain path (a folder ends with '/', '!' excludes, '*' only in an exclude)")
            continue
        if not line.startswith("!"):
            includes.append((number, line))
            continue
        kind = KIND_COMMENT.search(comment)
        if kind is None or kind.group(1) not in EXCLUDE_KINDS:
            problems.append(
                f"{SET_FILE.name}:{number}: an exclude must end with '# kind: <kind>', one of {', '.join(EXCLUDE_KINDS)}: anything"
                " else drops a file the code may need, so a person decides"
            )
            continue
        excludes.append((number, line.removeprefix("!"), kind.group(1)))
    return includes, excludes, problems


def pathspecs(includes: list[str], excludes: list[str]) -> list[str]:
    """The set as git pathspecs: an include is LITERAL, an exclude a glob ("dir/" excludes everything under it)."""
    return [f":(literal){p.rstrip('/')}" for p in includes] + [
        f":(exclude,glob){p}**" if p.endswith("/") else f":(exclude,glob){p}" for p in excludes
    ]


def included(path: str, include: str) -> bool:
    return path == include.rstrip("/") or path.startswith(include.rstrip("/") + "/")


def excluded(path: str, pattern: str) -> bool:
    """The same meaning as the exclude's git pathspec: "dir/" is everything under it; "*" matches within ONE name (git's glob magic)."""
    if pattern.endswith("/"):
        return path.startswith(pattern)
    return re.fullmatch(re.escape(pattern).replace(r"\*", "[^/]*"), path) is not None


def shipped_of(files: list[str], includes: list[str], excludes: list[str]) -> list[str]:
    return [f for f in files if any(included(f, i) for i in includes) and not any(excluded(f, e) for e in excludes)]


def tracked_in(specs: list[str]) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z", "--", *specs], cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def named_in_a_release(files: list[str] | None = None, read: Callable[[str], str | None] | None = None) -> dict[str, str]:
    """{path: where} for every chain of string constants on a release's root in clients/*.py (tests excepted), by AST: of the working
    tree, or of the given files and reader (a commit's tree)."""
    found: dict[str, str] = {}
    if files is None or read is None:
        sources = [(f"clients/{p.name}", p.read_text()) for p in sorted((ROOT / "clients").glob("*.py"))]
    else:
        sources = [(f, read(f) or "") for f in sorted(files) if f.startswith("clients/") and f.count("/") == 1 and f.endswith(".py")]
    for rel_path, source in sources:
        name = rel_path.split("/")[-1]
        if name.startswith("test_"):
            continue
        path = Path(name)
        try:
            parsed = ast.parse(source, filename=rel_path)
        except (SyntaxError, ValueError):
            continue  # refused by name in the needs pass
        for node in ast.walk(parsed):
            parts: list[str] = []
            x: ast.expr = node if isinstance(node, ast.BinOp) else ast.Constant(None)
            while isinstance(x, ast.BinOp) and isinstance(x.op, ast.Div) and isinstance(x.right, ast.Constant) and isinstance(x.right.value, str):
                parts.append(x.right.value)
                x = x.left
            if parts and isinstance(x, ast.Name) and x.id in RELEASE_NAMES:
                rel = "/".join(reversed(parts))
                made = rel.split("/")[0].startswith(MADE_BY_STAGING) or rel in MADE_BY_THE_MAKER
                made = made or rel == MAKER_FOLDER or rel.startswith(MAKER_FOLDER + "/")
                if not made:
                    found.setdefault(rel, f"clients/{path.name}:{node.lineno}")
    return found


def line_problems(text: str, files: list[str]) -> tuple[list[str], list[str], list[str]]:
    """(problems, includes, exclude patterns) of the set's LINES against a tree's tracked files: a line that cannot be parsed, an exclude
    without an allowed kind, a line (include OR exclude) that matches no tracked file, and an exclude that drops a file not of its kind.
    What the maker checks against the TAG's tree before it archives, and the first half of `--set`."""
    includes, excludes, problems = parse_set(text)
    for number, path in includes:
        if not any(included(f, path) for f in files):
            problems.append(f"{SET_FILE.name}:{number}: the include {path!r} matches no tracked file")
    for number, pattern, kind in excludes:
        dropped = [f for f in files if excluded(f, pattern)]
        if not dropped:
            problems.append(f"{SET_FILE.name}:{number}: the exclude {pattern!r} matches no tracked file (a misspelled exclude ships what it meant to drop)")
        wrong = [f for f in dropped if not EXCLUDE_KINDS[kind](f)]
        if wrong:
            problems.append(f"{SET_FILE.name}:{number}: the exclude {pattern!r} ({kind}) drops {len(wrong)} file(s) that are not {kind}, e.g. {wrong[0]!r}")
    if not includes and not problems:
        problems.append(f"{SET_FILE.name}: the set has no include")
    return problems, [p for _n, p in includes], [p for _n, p, _k in excludes]


# CL-491 road 1 (round 3): what the set must keep, read from fixed lists and from the files that RUN a release, not only from clients/*.py.
# (1) Folders that ship WHOLE: code loads or lists files in them by chains this check does not follow (`lay.xd / "current" / ...`,
# `Path(__file__).resolve().parents[1] / ...`, the API's own `config_dir.parent / FILE`), so a file under them may leave the set only
# through an exclude of an allowed kind; a set that no longer ships one of them whole is red.
WHOLE_FOLDERS = (
    "services/api/", "clients/", "config/", "skills/", "plugins/", "infra/service/", "infra/windows/", "scripts/wrappers/", "signing/",
)
# (2) What the installed units and the two wrappers RUN or read under the release: every `@XD@/current/<path>` of a unit template and
# every `$XD/current/<path>` of a wrapper must ship (the names the staging makes, `.venv` and the like, excepted).
RUN_PATH = re.compile(r"(?:@XD@|\$XD|\$\{XD\})/current/([A-Za-z0-9_.][A-Za-z0-9_./-]*)")
RUN_TEXT = ("infra/service/", "infra/windows/", "scripts/wrappers/")
# (3) What the BUILD of the service's wheel needs at the release's root: hatchling looks for the first .gitignore from services/api upward
# and stops at a .git; an installed release has no .git, so without its own .gitignore the search goes on into the install folders and
# the person's home (a home .gitignore could trim the wheel). The root .gitignore is the boundary every release so far shipped.
BUILD_NEEDS = (".gitignore",)


def run_paths(files: list[str], read: Callable[[str], str | None]) -> dict[str, str]:
    """{path: where} for every path under the release that a unit template or a wrapper runs, reads or sets."""
    found: dict[str, str] = {}
    for path in files:
        if not path.startswith(RUN_TEXT):
            continue
        text = read(path)
        for number, line in enumerate((text or "").splitlines(), start=1):
            for rel in RUN_PATH.findall(line):
                rel = rel.rstrip("/.")
                if rel and not rel.split("/")[0].startswith(MADE_BY_STAGING):
                    found.setdefault(rel, f"{path}:{number}")
    return found


def set_problems(
    text: str, files: list[str], required: tuple[str, ...], roots: tuple[str, ...], named: dict[str, str],
    read: Callable[[str], str | None] | None = None,
) -> list[str]:  # fmt: skip
    """Everything `--set` judges, on given data (the tests call it in memory): the lines; per FILE, nothing the code needs is dropped
    (only a reasoned exclude drops a file, and only of its kind); every shipped top-level name is in ALLOWED_ROOTS; every REQUIRED member
    and every path the host programs name inside an installed release is shipped."""
    problems, includes, excludes = line_problems(text, files)
    shipped = set(shipped_of(files, includes, excludes))
    covered = {f for f in files if any(included(f, i) for i in includes)}
    if read is not None:  # the second half of the kind rule: no shipped file needs an excluded one
        problems += needed_problems(shipped, covered - shipped, read)
    for folder in WHOLE_FOLDERS:  # (1) a whole-shipped folder: no file of it left out by a missing include
        left = [f for f in files if f.startswith(folder) and f not in covered]
        if left:
            problems.append(f"{folder} must ship WHOLE (code loads files in it by paths this check does not follow), but {len(left)} file(s) of it are not included, e.g. {left[0]!r}")
    for need in BUILD_NEEDS:  # (3)
        if need in files and need not in shipped:
            problems.append(f"{need!r} must ship: it is where the build of the service's wheel stops looking for ignore rules")
    for path in sorted(shipped):
        if path.split("/")[0] not in roots:
            problems.append(f"{path!r} would be shipped, but its top-level name is not in ALLOWED_ROOTS of {release_members.NAME}")

    def inside(path: str) -> bool:
        return path in shipped or any(s.startswith(path.rstrip("/") + "/") for s in shipped)

    for member in required:
        if member not in MADE_BY_THE_MAKER and not inside(member):
            problems.append(f"the REQUIRED member {member!r} is not inside {SET_FILE.name}")
    for path, where in sorted(named.items()):
        if not inside(path):
            problems.append(f"{where} names {path!r} inside an installed release, but it is not inside {SET_FILE.name}")
    if read is not None:  # (2)
        for path, where in sorted(run_paths(files, read).items()):
            if not inside(path):
                problems.append(f"{where} runs or reads {path!r} in an installed release, but it is not inside {SET_FILE.name}")
    return problems


# CL-491 road 1 (round 2, P1): the kind of an excluded file is judged by its name; its second half is that NO SHIPPED FILE NEEDS IT.
EXECUTED_TEXT = ("scripts/wrappers/", "infra/service/", "infra/windows/")  # shell wrappers and unit templates: their lines are read as paths
PY_ROOTS = ("services/api/src", "clients", "")  # where an absolute import resolves (the service's package root, the host programs, the root)


def _docstrings(tree: ast.AST) -> set[int]:
    """The ids of the docstring constants (a module's, a class's, a function's first statement): prose, not a path the code opens."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


Alt = tuple[str, list[str]]  # (a module's file, the __init__.py files of the packages above it, under the same base)


def _module_alts(module: str, base_dirs: list[str]) -> list[Alt]:
    parts = [p for p in module.split(".") if p]
    if not parts:
        return []
    alts: list[Alt] = []
    for d in base_dirs:
        ancestors = [f"{d}/{'/'.join(parts[:i])}/__init__.py".lstrip("/") for i in range(1, len(parts))]
        for tail in (".py", "/__init__.py"):
            alts.append((f"{d}/{'/'.join(parts)}{tail}".lstrip("/"), ancestors))
    return alts


def _anchor(here: str, level: int) -> str:
    """The folder a relative import of `level` dots starts from (1 = the file's own package)."""
    parts = here.split("/") if here else []
    return "/".join(parts[: len(parts) - (level - 1)]) if level - 1 <= len(parts) else ""


def needs_of_python(path: str, text: str) -> tuple[list[Alt], list[str], list[str]]:
    """(the modules it may import, the packages it star-imports, the path-shaped strings it names) of one shipped Python file, by AST:
    absolute and relative imports (also inside functions, under TYPE_CHECKING, in try), `from pkg import *`, and
    `importlib.import_module` / `__import__` with a constant name, ALSO through an alias (`from importlib import import_module as
    load`, `import importlib as il`) and with a constant RELATIVE name (".x", resolved against the file's own package); every string
    constant that is not a docstring, and every chain `a / "b" / "c"` of string constants, taken relative to the file's own folder AND to
    the repository root."""
    tree = ast.parse(text, filename=path)  # a SyntaxError is the caller's: needed_problems refuses such a file by name
    here = path.rsplit("/", 1)[0] if "/" in path else ""
    bases = [here, *PY_ROOTS]
    import_fns = {"import_module", "__import__"}
    importlib_names = {"importlib"}
    for node in ast.walk(tree):  # the aliases first: they can be bound anywhere in the file
        if isinstance(node, ast.ImportFrom) and node.module == "importlib":
            import_fns.update(a.asname or a.name for a in node.names if a.name == "import_module")
        elif isinstance(node, ast.Import):
            importlib_names.update(a.asname or a.name for a in node.names if a.name == "importlib")
    imports: list[Alt] = []
    stars: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports += _module_alts(alias.name, bases)
        elif isinstance(node, ast.ImportFrom):
            mod_bases = [_anchor(here, node.level)] if node.level else bases
            mod = node.module or ""
            imports += _module_alts(mod, mod_bases) if mod else []
            for alias in node.names:
                if alias.name == "*":
                    stars += [f"{d}/{mod.replace('.', '/')}".strip("/") for d in mod_bases] if mod else [d for d in mod_bases]
                else:  # `from a import b`: b may be a module
                    imports += _module_alts(f"{mod}.{alias.name}" if mod else alias.name, mod_bases)
        elif isinstance(node, ast.Call):
            fn = node.func
            called = (isinstance(fn, ast.Name) and fn.id in import_fns) or (
                isinstance(fn, ast.Attribute) and fn.attr == "import_module" and isinstance(fn.value, ast.Name) and fn.value.id in importlib_names
            )
            given = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "name"), None)
            if called and isinstance(given, ast.Constant) and isinstance(given.value, str):  # by position OR by keyword (name=...)
                name = given.value
                level = len(name) - len(name.lstrip("."))
                imports += _module_alts(name.lstrip("."), [_anchor(here, level)] if level else bases)
    skip = _docstrings(tree)
    strings: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            parts: list[str] = []
            x: ast.expr = node
            while isinstance(x, ast.BinOp) and isinstance(x.op, ast.Div) and isinstance(x.right, ast.Constant) and isinstance(x.right.value, str):
                parts.append(x.right.value)
                x = x.left
            if parts:
                strings.append("/".join(reversed(parts)))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip and "\n" not in node.value:
            strings.append(node.value)
    names = [n for s in strings for n in (f"{here}/{s}".lstrip("/"), s) if s.strip()]
    return imports, stars, names


def is_python_script(text: str) -> bool:
    """A file without the .py name that is Python all the same: its first line is a python shebang (scripts/postman-watch)."""
    first = text.split("\n", 1)[0]
    return first.startswith("#!") and "python" in first


def _direct_submodule(path: str, package: str) -> bool:
    rest = path[len(package) + 1 :] if package else path
    if package and not path.startswith(package + "/"):
        return False
    return (rest.endswith(".py") and "/" not in rest) or (rest.count("/") == 1 and rest.endswith("/__init__.py"))


PATH_TOKEN = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_./-]*/[A-Za-z0-9_./-]*")


def needed_problems(shipped: set[str], dropped: set[str], read: Callable[[str], str | None]) -> list[str]:
    """Every shipped file that NEEDS a dropped one: a Python module that imports it, or a shipped Python file, wrapper or unit
    template that names it (or a folder that holds only dropped files) as a path. A name matches only when it resolves, from the
    file's own folder or from the repository root, to exactly a dropped file or a dropped folder: a word like "tests" in prose never
    does. Blind spots: a path built at run time (a variable, an f-string), an import through a changed sys.path, and anything a
    non-Python file other than a wrapper or a unit template names."""
    dropped_dirs = {d for f in dropped for d in ["/".join(f.split("/")[:i]) for i in range(1, f.count("/") + 1)]}
    dropped_dirs = {d for d in dropped_dirs if not any(s.startswith(d + "/") for s in shipped)}

    def hit(name: str) -> str | None:
        n = name.strip().strip("/").removeprefix("./")
        while n.startswith("../"):
            n = n[3:]
        n = "/".join(p for p in n.split("/") if p not in ("", "."))
        if n in dropped:
            return n
        if n in dropped_dirs:
            return n + "/"
        return None

    every = shipped | dropped
    problems: list[str] = []
    for path in sorted(shipped):
        text = read(path)
        if text is None:
            continue
        if path.endswith(".py") or is_python_script(text):
            try:
                imports, stars, names = needs_of_python(path, text)
            except (SyntaxError, ValueError):
                problems.append(f"{path} cannot be parsed as Python: the check refuses a shipped file it cannot read")
                continue
            for main, ancestors in imports:  # a module that exists needs itself AND the __init__.py of every package above it
                need = next((f for f in (main, *ancestors) if f in dropped), None) if main in every else None
                if need is not None:
                    problems.append(f"{path} imports {main!r}, which needs {need!r}, which the set excludes: a shipped module needs it")
                    break
            for package in stars:  # the wide rule: a star import from a package with ANY excluded direct submodule
                if f"{package}/__init__.py".lstrip("/") in every and any(_direct_submodule(f, package) for f in dropped):
                    problems.append(f"{path} star-imports {package!r}, which has an excluded submodule: a shipped module may need it")
                    break
        elif path.startswith(EXECUTED_TEXT):
            names = PATH_TOKEN.findall(text)
            here = path.rsplit("/", 1)[0]
            names = [m for t in names for m in (t, f"{here}/{t}")]
        else:
            continue
        for name in names:
            found = hit(name)
            if found is not None:
                problems.append(f"{path} names {found!r}, which the set excludes: a shipped file needs it")
                break
    return problems


COMMIT_ID = re.compile(r"[0-9a-f]{40}")  # the maker passes the tag's full commit id (make-release-assets.sh checks the same shape)
BAD_COMMIT = "check_release_members: --commit takes a full 40-hex commit id, nothing else (no ref, no option): refused before any git call"


def checked_commit(commit: str) -> str:
    """The commit id, or a refusal BEFORE any git call: a value that starts with a dash would be read by git as an option."""
    if not COMMIT_ID.fullmatch(commit):
        raise SystemExit(BAD_COMMIT)
    return commit


def commit_reader(commit: str) -> tuple[list[str], Callable[[str], str | None]]:
    """(the commit's tracked files, a reader of their text), WITHOUT any archive or export: `git ls-tree` gives the names and ONE batched
    `git cat-file --batch` gives the contents (each requested as `<commit>:<path>` on its stdin). The preflight judges the TAG's own tree
    with it, never the working tree, and nothing that looks like an export runs before its judgement."""
    files = tree_files(commit)
    wanted = "".join(f"{checked_commit(commit)}:{f}\n" for f in files).encode()
    out = subprocess.run(["git", "cat-file", "--batch"], cwd=ROOT, input=wanted, capture_output=True, check=True).stdout
    texts: dict[str, str] = {}
    at = 0
    for name in files:
        header_end = out.index(b"\n", at)
        header = out[at:header_end].split()
        if len(header) != 3:  # "<name> missing": no content
            at = header_end + 1
            continue
        size = int(header[2])
        body = out[header_end + 1 : header_end + 1 + size]
        at = header_end + 1 + size + 1
        if header[1] == b"blob" and size <= 4 * 1024 * 1024:
            texts[name] = body.decode("utf-8", "replace")
    return files, texts.get


def judge(text: str, files: list[str], read: Callable[[str], str | None], install_sh: str | Path) -> list[str]:
    """The FULL judgement of a set, the same for `--set` (the working tree) and for the maker's preflight (the tag's tree)."""
    required, roots = installer_lists(install_sh, name="install.sh")[:2]
    return set_problems(text, files, required, roots, named_in_a_release(files, read), read)


def tree_files(commit: str | None = None) -> list[str]:
    cmd = ["git", "ls-tree", "-r", "-z", "--name-only", "--end-of-options", checked_commit(commit)] if commit else ["git", "ls-files", "-z"]
    out = subprocess.run(cmd, cwd=ROOT, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tar", type=Path)
    ap.add_argument("--tree", action="store_true")
    ap.add_argument("--set", action="store_true")
    ap.add_argument("--pathspecs", type=Path, default=None)
    ap.add_argument("--commit", default=None)
    ap.add_argument("--install-sh", type=Path, default=None)
    args = ap.parse_args()
    if args.commit is not None and not COMMIT_ID.fullmatch(args.commit):  # before ANY git call
        print(BAD_COMMIT, file=sys.stderr)
        return 1
    if args.pathspecs is not None:
        # the maker: the TAG's set, judged line by line against the TAG's tree (--commit), before any archive is made
        try:
            text = sys.stdin.read() if str(args.pathspecs) == "-" else args.pathspecs.read_text()
            if args.commit:  # the maker: the SAME full judgement as --set, on the TAG's own tree, before anything is exported or built
                files, read = commit_reader(args.commit)
                problems = judge(text, files, read, read("install.sh") or "")
                _p, includes, excludes = line_problems(text, files)
            else:
                problems, includes, excludes = line_problems(text, tree_files())
        except (OSError, subprocess.CalledProcessError):
            problems, includes, excludes = [f"{args.pathspecs} or the commit's tree cannot be read"], [], []
        if problems:
            for line in problems:
                print(f"check_release_members: {line}", file=sys.stderr)
            return 1
        sys.stdout.write("".join(spec + "\0" for spec in pathspecs(includes, excludes)))
        return 0
    # Only the working-tree checks may lack the default installer. Explicit inputs,
    # tags and tarballs always have to supply their own installer.
    installer = args.install_sh or ROOT / "install.sh"
    public_lists = None
    if (args.set or args.tree) and args.install_sh is None and not IS_PRIVATE_COPY and not installer.exists():
        mode = "--set" if args.set else "--tree"
        print(f"check_release_members {mode}: skipped installer checks because the public copy omits install.sh")
        try:
            public_lists = release_members.parse(tree_json())
        except (OSError, release_members.MembersRefused) as exc:
            problem = str(exc) if isinstance(exc, release_members.MembersRefused) else f"{release_members.NAME} cannot be read"
            print(f"check_release_members: {problem}", file=sys.stderr)
            return 1
    if args.set:
        try:
            text = SET_FILE.read_text()
        except OSError:
            text = None
        if text is None:
            problems = [f"{SET_FILE.name} cannot be read"]
        else:
            files = tree_files()
            def read(rel: str) -> str | None:
                try:
                    return (ROOT / rel).read_text(errors="replace")
                except OSError:
                    return None

            if public_lists is None:
                problems = judge(text, files, read, installer)
            else:
                # The set still names the private installer. Blank only that include,
                # preserving line numbers and checking the remaining set against git.
                text = "\n".join(
                    "" if line.partition("#")[0].strip() == "install.sh" and "install.sh" not in files else line
                    for line in text.splitlines()
                )
                required, roots = public_lists[:2]
                problems = set_problems(text, files, required, roots, named_in_a_release(files, read), read)
            _p, includes, excludes = line_problems(text, files)
            if not problems and sorted(shipped_of(files, includes, excludes)) != sorted(tracked_in(pathspecs(includes, excludes))):
                problems.append("the check's reading of the set differs from git's pathspecs (git ls-files): the release would ship something else")
    elif args.tree and public_lists is not None:
        problems = tree_problems(public_lists[1])
    elif args.tree:
        helper = installer_lists(installer)
        roots = helper[1]
        # CL-672: the tree's own file, strict, and the same as the helper; then every top-level name of the tree is in the closed list
        try:
            problems = json_vs_helper(release_members.parse(tree_json()), helper)
        except (OSError, release_members.MembersRefused) as exc:
            problems = [str(exc) if isinstance(exc, release_members.MembersRefused) else f"{release_members.NAME} cannot be read"]
        problems += tree_problems(roots)
    elif args.tar:
        # CL-672: the MADE tarball's own file is required, strict and the same as the helper; the members are checked against both (equal when valid).
        # CL-739: the helper is the one INSIDE that tarball (its own install.sh) unless an installer is named: a release is judged by its own two lists.
        try:
            if args.install_sh is not None:
                helper = installer_lists(args.install_sh)
            else:
                own = tar_install_sh(args.tar)
                if own is None:
                    raise release_members.MembersRefused("missing member: install.sh")
                helper = installer_lists(own, name="the tarball's install.sh")
            required, roots, max_members, max_bytes = helper
            raw = tar_json(args.tar)
            if raw is None:
                problems = [f"missing member: {release_members.NAME}"]
            else:
                lists = release_members.parse(raw)
                problems = json_vs_helper(lists, helper)
                problems += tar_problems(args.tar, (*lists[0], release_members.NAME), lists[1], lists[2], lists[3])
            problems += tar_problems(args.tar, required, roots, max_members, max_bytes)
            problems = sorted(set(problems))
            if not problems:  # CL-672: the readers' last rule (plain names, no case clash), LAST here too: a tarball refused today keeps today's lines
                with tarfile.open(args.tar, "r:gz") as tar:
                    problems = release_members.name_problems([(m.name, m.isdir()) for m in tar])
        except release_members.MembersRefused as exc:
            problems = [str(exc)]
        except (tarfile.TarError, OSError, EOFError) as exc:
            problems = [f"the tarball cannot be read ({type(exc).__name__})"]
    else:
        ap.error("--tar, --tree, --set or --pathspecs")
    for line in problems:
        print(f"check_release_members: {line}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
