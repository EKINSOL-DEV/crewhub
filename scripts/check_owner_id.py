#!/usr/bin/env python3
"""CL-327 / CL-328: the two guards of the owner id, run by scripts/check.sh (they were two tests in services/api/tests/test_owner_from_setup.py).

  check_owner_id.py            scan the tree: where the owner id is captured and kept, and where the desktop-only flag is named
  check_owner_id.py --self-test   planted cases, in memory: each kind of capture, and a flag use in a file the guard once skipped, must be caught

In the desktop app the id chosen for the first account BECOMES the owner id, so nothing may keep a copy of it. Exit 1 prints one line per offender."""

import ast
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "services" / "api" / "src" / "crewhub_loops"


def _is_owner_source(node: ast.AST) -> bool:
    """`<anything>.owner_user_id` or a call of `Settings()`."""
    if isinstance(node, ast.Attribute) and node.attr == "owner_user_id":
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Settings"
    )


def _tainted(node: ast.AST, names: set[str]) -> bool:
    """The value comes from the owner id (or a Settings()), directly or through a local name that was assigned from it."""
    for n in ast.walk(node):
        if _is_owner_source(n) or (
            isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in names
        ):
            return True
    return False


def _assigned(node: ast.AST) -> list[tuple[ast.expr, ast.expr]]:
    """(target, value) of every assignment form: `=`, `: T =`, `+=`, and the walrus."""
    out: list[tuple[ast.expr, ast.expr]] = []
    for n in ast.walk(node):
        if isinstance(n, ast.Assign):
            out += [(t, n.value) for t in n.targets]
        elif isinstance(n, ast.AnnAssign) and n.value is not None:
            out.append((n.target, n.value))
        elif isinstance(n, ast.AugAssign):
            out.append((n.target, n.value))
        elif isinstance(n, ast.NamedExpr):
            out.append((n.target, n.value))
    return out


def _taint_names(scope: ast.AST) -> set[str]:
    """Local names that hold the owner id (or a Settings()), followed through `b = a` hops until nothing new is found."""
    names: set[str] = set()
    changed = True
    while changed:
        changed = False
        for target, value in _assigned(scope):
            if isinstance(target, ast.Name) and target.id not in names and _tainted(value, names):
                names.add(target.id)
                changed = True
    return names


def captures(source: str, name: str = "<source>") -> list[tuple[str, str, str]]:
    """Every place that takes the owner id (or a Settings()) and KEEPS it beyond one call: a module or class level value, a default argument, an
    attribute of self or cls (assigned, annotated, augmented or by walrus, also through a local name), a cached function, and a local that a nested
    function or lambda keeps. Returns (file, function, kind), one entry per occurrence (a second capture in the same function counts again)."""
    tree = ast.parse(source)
    found: list[tuple[str, str, str]] = []
    module_names = _taint_names(
        ast.Module(
            body=[
                t
                for t in tree.body
                if not isinstance(t, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            ],
            type_ignores=[],
        )
    )
    for top in tree.body:
        if (
            isinstance(top, (ast.Assign, ast.AnnAssign))
            and top.value is not None
            and _tainted(top.value, module_names)
        ):
            found.append((name, "<module>", "module-level value"))
        if isinstance(top, ast.ClassDef):
            for item in top.body:
                if (
                    isinstance(item, (ast.Assign, ast.AnnAssign))
                    and item.value is not None
                    and _tainted(item.value, module_names)
                ):
                    found.append((name, top.name, "class-level value"))
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for default in [*fn.args.defaults, *[d for d in fn.args.kw_defaults if d is not None]]:
            if _tainted(default, module_names):
                found.append((name, fn.name, "default argument"))
        for dec in fn.decorator_list:
            if "cache" in ast.unparse(dec) and any(_tainted(n, module_names) for n in fn.body):
                found.append((name, fn.name, "cached function"))
        params = {a.arg for a in [*fn.args.args, *fn.args.kwonlyargs]}
        local = _taint_names(fn) | module_names
        if "owner_user_id" in params:
            local.add("owner_user_id")  # a parameter of that name IS the owner id
        for target, value in _assigned(fn):
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id in ("self", "cls")
                and _tainted(value, local)
            ):
                found.append((name, fn.name, "attribute set"))
        taint = _taint_names(fn)
        if taint:
            for n in ast.walk(fn):
                if n is not fn and isinstance(
                    n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
                ):
                    used = {
                        m.id
                        for m in ast.walk(n)
                        if isinstance(m, ast.Name) and isinstance(m.ctx, ast.Load)
                    }
                    if used & taint:
                        found.append((name, fn.name, "closure keeps a local"))
    return sorted(found)


# The captures that exist today: (file, function, kind) -> (how many, why it is safe). The COUNT is exact: one more capture in an allowed function
# fails the scan, so it is decided here, in review.
KNOWN_CAPTURES: dict[tuple[str, str, str], tuple[int, str]] = {
    ("api/main.py", "create_app", "closure keeps a local"): (
        1,
        "closures keep the Settings OBJECT (the same one as state.settings), not a copy of the owner id; `adopt` changes its attribute in place",
    ),
    ("auth/setup.py", "__init__", "attribute set"): (
        1,
        "SetupService.owner_user_id: read only with the desktop flag OFF, where the value never changes; with the flag on the chosen id is not compared",
    ),
    ("domain/delegations.py", "decorate", "closure keeps a local"): (
        1,
        "`owner` is assigned and used inside ONE call (per call, not kept)",
    ),
    ("domain/delegations.py", "delegated_write", "closure keeps a local"): (
        2,
        "the same per-call local, seen from the outermost decorator factory",
    ),
}


def unexpected(found: list[tuple[str, str, str]]) -> list[str]:
    """What the scan found that KNOWN_CAPTURES does not allow: a kind that is not listed, or MORE occurrences than the exact count."""
    problems = []
    for key, count in sorted(Counter(found).items()):
        allowed = KNOWN_CAPTURES.get(key, (0, ""))[0]
        if count > allowed:
            problems.append(f"{key}: {count} found, {allowed} allowed")
    return problems


def scan_source_tree() -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text()
        if "owner_user_id" not in text and "Settings(" not in text:
            continue  # nothing in it can capture the owner id
        found += captures(text, str(path.relative_to(SRC)))
    return found


FLAG = "owner_from_setup"  # matched case-insensitively: settings are read from CHL_OWNER_FROM_SETUP, and pydantic-settings is not case sensitive
FLAG_ALLOWED = {
    "apps/desktop/sidecar/entry.py": "the one place that sets it (serve_environment)",
    "services/api/src/crewhub_loops/settings.py": "the field; the environment name CHL_OWNER_FROM_SETUP is derived from it (prefix CHL_, case-insensitive)",
    "services/api/src/crewhub_loops/auth/owner.py": "reads the field",
    "services/api/src/crewhub_loops/auth/setup.py": "reads the field",
    "services/api/src/crewhub_loops/domain/desktop_sharing.py": "reads the field (CL-347: the Tailscale name is a desktop-app feature; the one place of it that names the flag)",
    "services/api/tests/test_desktop_sharing.py": "the tests of that feature (they build a Settings with the flag)",
    "services/api/tests/test_owner_from_setup.py": "the tests of the resolver (they build a Settings with the flag)",
    "services/api/tests/test_real_door_desktop.py": "the real-door tests of the desktop setting (CL-610.9): they build a Settings with the flag, and nothing else",
    "scripts/gen_route_access.py": "the access-file generator builds the desktop-sidecar Settings with the flag only to render docs/route-access.txt; it runs in check.sh, never in the product",
    "scripts/check_owner_id.py": "this guard",
}
SKIP_PARTS = {
    ".git",
    "node_modules",
    "dist",
    "target",
    ".venv",
    "__pycache__",
    ".tmp",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
}


def tracked_files() -> list[Path]:
    """The repository's tracked files (`git ls-files`), or a walk that skips the build and dependency folders when there is no git."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, timeout=20
        ).stdout
        return [ROOT / name for name in out.decode().split("\0") if name]
    except (OSError, subprocess.SubprocessError):
        return [
            p
            for p in ROOT.rglob("*")
            if p.is_file() and not SKIP_PARTS & set(p.relative_to(ROOT).parts)
        ]


def read_small(path: Path) -> str:
    if path.stat().st_size > 3_000_000:
        raise OSError("too large to be a text file of ours")
    return path.read_text()


def flag_offenders(files: list[Path], read=read_small, root: Path = ROOT, allowed=FLAG_ALLOWED) -> list[str]:
    found = []
    for path in files:
        relative = path.relative_to(root).as_posix()
        if relative in allowed:
            # An allowed path is skipped UNREAD, so it must be the file itself: a symlink there would hide its target. `is_symlink` is an lstat of the
            # path itself (the link is not followed), so a link to anything is an offender, whatever it points at. Parent folders are not checked on
            # purpose: this guard reads TRACKED files only, and git does not follow symlinked folders, so a path behind a symlinked folder cannot be tracked.
            if path.is_symlink():
                found.append(relative)
            continue
        if SKIP_PARTS & set(path.parts):
            continue
        try:
            text = read(path)
        except (UnicodeDecodeError, OSError):
            continue
        if FLAG in text.lower():
            found.append(relative)
    return found


def self_test_captures() -> None:
    """Planted sources: every kind of capture is found, and one more capture in an allowed function fails the scan."""
    plain = (
        "from crewhub_loops.settings import Settings\n"
        "OWNER = Settings().owner_user_id\n"
        "class Keeper:\n"
        "    def __init__(self, settings):\n"
        "        self.owner = settings.owner_user_id\n"
        "def f(owner=Settings().owner_user_id):\n"
        "    return owner\n"
        "def g(settings):\n"
        "    who = settings.owner_user_id\n"
        "    return lambda: who\n"
    )
    kinds = {kind for _f, _fn, kind in captures(plain, "planted.py")}
    assert {
        "module-level value",
        "attribute set",
        "default argument",
        "closure keeps a local",
    } <= kinds
    # the three the review named: an annotated attribute, a hop through a local name, and a SECOND capture inside an already allowed function
    annotated = "class K:\n    def __init__(self, settings):\n        self.owner: str = settings.owner_user_id\n"
    assert ("planted.py", "__init__", "attribute set") in captures(annotated, "planted.py")
    hop = "class K:\n    def __init__(self, settings):\n        who = settings.owner_user_id\n        again = who\n        self.owner = again\n"
    assert ("planted.py", "__init__", "attribute set") in captures(hop, "planted.py")
    augmented = "class K:\n    def __init__(self, settings):\n        self.owner = ''\n        self.owner += settings.owner_user_id\n"
    assert ("planted.py", "__init__", "attribute set") in captures(augmented, "planted.py")
    walrus = "class K:\n    def __init__(self, settings):\n        self.owner = (who := settings.owner_user_id)\n"
    assert ("planted.py", "__init__", "attribute set") in captures(walrus, "planted.py")
    real = (SRC / "api" / "main.py").read_text()
    line = "    settings = settings or Settings()\n"
    assert real.count(line) == 1
    second = real.replace(
        line,
        line
        + "    _stale = settings.owner_user_id\n    holder.owner = _stale\n    self.kept = _stale\n",
        1,
    )
    assert unexpected(captures(real, "api/main.py")) == []
    assert unexpected(captures(second, "api/main.py")), (
        "a second capture inside an allowed function must fail the scan"
    )
    again = real.replace(
        line,
        line
        + "    _stale = settings.owner_user_id\n    self.kept = _stale\n    f = lambda: _stale\n",
        1,
    )
    assert unexpected(captures(again, "api/main.py"))
    setup = (SRC / "auth" / "setup.py").read_text()
    needle = "        self.owner_user_id = owner_user_id\n"
    assert setup.count(needle) == 1
    assert unexpected(
        captures(
            setup.replace(needle, needle + "        self.also = owner_user_id\n", 1),
            "auth/setup.py",
        )
    )

def self_test_flag() -> None:
    """A planted use of the name under services/api/src (a path an earlier version of the guard did not read) is an offender."""
    planted = ROOT / "services" / "api" / "src" / "crewhub_loops" / "planted_elsewhere.py"
    fake = {planted: "OWNER = os.environ.get('CHL_OWNER_FROM_SETUP')\n"}
    assert flag_offenders([planted], read=lambda p: fake[p]) == [
        "services/api/src/crewhub_loops/planted_elsewhere.py"
    ]
    # The one allowed test file is allowed by its EXACT repository path (a dict lookup of the whole relative path): a look-alike is an offender.
    exact = "services/api/tests/test_real_door_desktop.py"
    assert flag_offenders([ROOT / exact], read=lambda p: "FLAG = 'owner_from_setup'\n") == []
    for lookalike in (
        exact + ".bak",
        exact[: -len(".py")] + "_2.py",
        "services/api/tests/test_real_door_desktop.PY",
        "services/api/tests/sub/test_real_door_desktop.py",
        "services/api/test_real_door_desktop.py",
        "other/" + exact,
        "services/api/tests/test_real_door_rights.py",
    ):
        twin = ROOT / lookalike
        assert flag_offenders([twin], read=lambda p: "FLAG = 'owner_from_setup'\n") == [lookalike], lookalike
    # An allowed path that is a SYMLINK is an offender (it would be skipped unread, hiding its target); an allowed REGULAR file still passes. Real
    # files in a throwaway folder: the same function, with that folder as the root and its two names as the allowlist.
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "target.txt").write_text("FLAG = 'owner_from_setup'\n")
        (base / "regular.py").write_text("FLAG = 'owner_from_setup'\n")
        (base / "linked.py").symlink_to(base / "target.txt")
        allowed = {"regular.py": "a regular allowed file", "linked.py": "an allowed path planted as a symlink"}
        assert flag_offenders([base / "regular.py"], root=base, allowed=allowed) == []
        assert flag_offenders([base / "linked.py"], root=base, allowed=allowed) == ["linked.py"]
    compose = ROOT / "infra" / "docker-compose.planted.yml"
    assert flag_offenders(
        [compose], read=lambda p: "environment:\n  - chl_owner_from_setup=1\n"
    ) == ["infra/docker-compose.planted.yml"]


def check_captures() -> list[str]:
    found = scan_source_tree()
    problems = [
        f"the owner id is captured and kept here: {p}. In the desktop app it changes when the first account is made (CL-327); either read it per call "
        "(state.settings.owner_user_id, a function argument) or name it in KNOWN_CAPTURES with its exact count and the reason it is safe"
        for p in unexpected(found)
    ]
    counts = Counter(found)
    for key, (count, _why) in KNOWN_CAPTURES.items():
        if counts[key] != count:
            problems.append(f"{key}: the exception says {count}, the scan finds {counts[key]}: update it")
    return problems


def check_flag() -> list[str]:
    problems = [
        f"{name}: names the desktop-only flag; it may be named only in {sorted(FLAG_ALLOWED)}" for name in flag_offenders(tracked_files())
    ]
    entry = ROOT / "apps/desktop/sidecar/entry.py"
    if not re.search(r'"CHL_OWNER_FROM_SETUP": "1"', entry.read_text()):
        problems.append("apps/desktop/sidecar/entry.py no longer sets CHL_OWNER_FROM_SETUP")
    problems += [f"{name}: listed in FLAG_ALLOWED but not a file" for name in FLAG_ALLOWED if not (ROOT / name).is_file()]
    return problems


def main(argv: list[str]) -> int:
    if argv[1:] == ["--self-test"]:
        self_test_captures()
        self_test_flag()
        return 0
    problems = check_captures() + check_flag()
    print("\n".join(problems))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
