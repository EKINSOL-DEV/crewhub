#!/usr/bin/env python3
"""CL-853 B2b: every governed write site of the API package is reached by the test run.

A SITE is a product function that executes a statement writing a governed table
(`auth/write_catalogue.GOVERNED`), read from the source by `scripts/write_scan.py`; a function that
writes a table whose trigger writes a governed one counts too (read from the migrated schema). The
strict API test run (`-o write_sites_seen=<file>`, B2a) lists the product functions that issued a
journalled governed write. This check compares the two:

- NEW: a site no test run reached, that is not on `scripts/write-not-exercised-baseline.txt`. The PR that
  adds a governed write adds the test that reaches it. The baseline can only shrink (it is the 4th path
  of `check_baseline_growth.py`); it is EMPTY today.
- STALE: a baseline line whose site a test now reaches, or that is no site any more: delete the line.
- a function the run saw that the scanner does not list as a site: the scanner is blind there.
- UNRESOLVED: a statement whose table the scanner cannot name (a placeholder table, an unreadable text,
  an unknown receiver, a forwarding helper no caller reads: the scanner fails closed). It fails, unless the function is on `scripts/write-generic-executors.txt` (see below)
  or its line `site | UNRESOLVED: why` is in the baseline, which only the coordinator's word allows.
- UNOBSERVED: a governed site that takes no `tx` and opens no transaction of its own, or a function that
  builds a `Tx(...)` from a bare connection and calls a governed site by name: its rows would not be
  journalled. Same road as UNRESOLVED (`site | UNOBSERVED: why`).
- THE LOCK: `FAIL_ON_NEW_SITES` cannot be on while an UNRESOLVED or UNOBSERVED line exists in the baseline: such a
  line says the picture has a hole, and a check that fails new sites on a picture with a hole proves
  nothing. (Tested: FAIL_ON_NEW_SITES = True with such a line fails.)

`scripts/write-generic-executors.txt` is the FIXED, pinned list of the functions that execute text that is
data (a journal statement checked before it runs, a plugin's own SQL, migration files): one line each,
`function | reason | guard | test | n=<count>`, where the test (`tests/<file>::<name>`, which must exist) shows the
guard refusing a governed write, and `n` is the number of execution calls in the function (a new one
is not covered by the guard: the line goes stale until it is read again). A line is added only with the coordinator's word (it is on
`check_baseline_growth.py`'s list); a function on it that no longer holds such a statement is STALE.

The seen file must be whole: `version` 1, `complete` true, every worker that started reported, a
collection of at least a thousand tests, the arguments the whole test root. Every test function in
the source must appear among the tests started under the default pytest discovery patterns. A
missing, damaged or partial file fails the check.

Honest limits: it reads names and calls, not a proof; a `.query*` whose text cannot be read is not judged
(the second net of the scanner still reads every upper-case statement in a string); `a.b()` is matched by
its bare name. Checks against honest mistakes, not against someone who writes the files themselves.

Run from `services/api`: `.venv/bin/python ../../scripts/check_write_sites.py <seen file>`.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "services" / "api" / "src"))

import write_scan as ws  # noqa: E402

BASELINE = Path(__file__).resolve().parent / "write-not-exercised-baseline.txt"
GENERIC = Path(__file__).resolve().parent / "write-generic-executors.txt"
FAIL_ON_NEW_SITES = True
SEEN_VERSION = 1
MIN_COLLECTED = 1000
PYTHON_FILES = ["test_*.py", "*_test.py"]  # pytest's own default: the pattern a whole run collects by


@dataclass(frozen=True)
class Generic:
    function: str
    reason: str
    guard: str
    test: str
    n: int


def read_lines(path: Path) -> list[str]:
    """The lines of a pinned list: strict UTF-8, LF only, no blank line, no comment line."""
    raw = path.read_bytes()
    if b"\r" in raw:
        raise ValueError(f"{path.name}: a carriage return")
    return [x for x in raw.decode("utf-8").split("\n") if x.strip() and not x.startswith("#")]


def parse_baseline(lines: list[str]) -> tuple[dict[str, str], list[str]]:
    out: dict[str, str] = {}
    problems: list[str] = []
    for line in lines:
        site, sep, reason = (p.strip() for p in line.partition("|"))
        if not sep or not site or not reason:
            problems.append(f"baseline line without `site | reason`: {line[:80]}")
        elif site in out:
            problems.append(f"baseline names {site} twice")
        else:
            out[site] = reason
    return out, problems


def parse_generic(lines: list[str]) -> tuple[list[Generic], list[str]]:
    out: list[Generic] = []
    problems: list[str] = []
    for line in lines:
        parts = [p.strip() for p in line.split("|")]
        count = re.fullmatch(r"n=(\d+)", parts[4]) if len(parts) == 5 else None
        if count is None or not all(parts):
            problems.append(
                f"generic executor line needs `function | reason | guard | test | n=<number>`: {line[:80]}"
            )
        else:
            out.append(Generic(parts[0], parts[1], parts[2], parts[3], int(count.group(1))))
    return out, problems


def trigger_closure(conn: object, governed: frozenset[str]) -> dict[str, set[str]]:
    """table -> governed tables a write to it reaches through triggers, however many hops (read from the
    migrated schema; a fixed point, so a cycle ends)."""
    direct: dict[str, set[str]] = {}
    rows = conn.execute("SELECT tbl_name, sql FROM sqlite_master WHERE type = 'trigger'")  # type: ignore[attr-defined]
    for table, sql in rows:
        for _schema, target in ws.write_targets(sql or ""):
            direct.setdefault(str(table).lower(), set()).add(target)
    reach = {t: set(v) for t, v in direct.items()}
    changed = True
    while changed:
        changed = False
        for table, hit in reach.items():
            more = set().union(*(reach.get(x, set()) for x in hit)) - hit
            if more:
                hit |= more
                changed = True
    return {t: hit & governed for t, hit in reach.items() if hit & governed}


WRITE_VERB = re.compile(r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO)\b", re.I)


def trigger_problems(conn: object) -> list[str]:
    """Triggers of the migrated schema with a write whose target cannot be read: every write verb of the body
    (comments out, quote-aware; `DO UPDATE` of an upsert is part of its INSERT) must have a table name the
    scanner reads. Such a trigger could reach a governed table unseen, so it is a problem, never skipped."""
    out: list[str] = []
    rows = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")  # type: ignore[attr-defined]
    for name, sql in rows:
        for body in (ws.strip_comments(sql or ""), ws.sqlite_words(sql or "")):
            begin = re.search(r"\bBEGIN\b", body, re.I)
            body = re.sub(r"\bDO\s+UPDATE\b", "DO", body[begin.end() :] if begin else body, flags=re.I)
            found = [m for m in ws.WRITE_SQL.finditer(body) if m.group(2).lower() not in ws.NOT_TABLES and m.group(2) != "{}"]
            if len(WRITE_VERB.findall(body)) != len(found):
                out.append(f"trigger {name}: a write whose target table cannot be read")
                break
    return out


def governed_sites(
    scanner: ws.Scanner, governed: frozenset[str], closure: dict[str, set[str]]
) -> dict[str, set[str]]:
    sites: dict[str, set[str]] = {}
    for ident, fn in scanner.funcs.items():
        reached = set(fn.writes)
        for table in fn.writes:
            reached |= closure.get(table, set())
        if reached & governed:
            sites[ident] = reached & governed
    return sites


def unobserved_items(scanner: ws.Scanner, sites: dict[str, set[str]]) -> dict[str, str]:
    """A governed site with no `tx` and no transaction of its own; a builder of `Tx(...)` that calls a
    site by its bare name."""
    out: dict[str, str] = {}
    for ident in sites:
        fn = scanner.funcs[ident]
        if not fn.takes_tx and not fn.holds:
            out[ident] = "takes no tx and opens no transaction"
    bare = {scanner.funcs[i].bare: i for i in sites}
    for ident, fn in scanner.funcs.items():
        if fn.builds_tx and ident not in sites:
            for name in sorted(fn.calls & set(bare)):
                out[f"{ident} -> {bare[name]}"] = (
                    "builds a Tx from a bare connection and calls a site"
                )
    return out


def _test_names(prefix: str, body: list[ast.stmt]) -> set[str]:
    """Module functions and test methods, independent of pytest's active patterns and parameters."""
    names = set()
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
            names.add(f"{prefix}::{node.name}")
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            names.update(_test_names(f"{prefix}::{node.name}", node.body))
    return names


def test_functions_on_disk(tests_dir: Path) -> tuple[int, set[str]]:
    """Keep the original count floor. Many parameter cases can mask an omitted function, so
    independently read the identities in every Python source under tests too."""
    count = 0
    names: set[str] = set()
    for path in sorted(tests_dir.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        count += len(re.findall(r"^\s*(?:async\s+)?def test_\w*\(", source, re.M))
        names.update(_test_names(path.relative_to(tests_dir.parent).as_posix(), ast.parse(source).body))
    return count, names


def seen_problems(doc: object, on_disk: int = 0, expected: set[str] | None = None) -> list[str]:
    if not isinstance(doc, dict):
        return ["the seen file is not a JSON object"]
    out: list[str] = []
    if doc.get("version") != SEEN_VERSION:
        out.append("the seen file has another version")
    if doc.get("complete") is not True:
        out.append(
            "the seen file is from a run that was not whole and green (complete is not true)"
        )
    started, reported = doc.get("workers_started"), doc.get("workers_reported")
    if not isinstance(started, int) or started != reported:
        out.append("a test worker did not report its seen functions")
    collected = doc.get("collected")
    if not isinstance(collected, int) or isinstance(collected, bool) or collected < MIN_COLLECTED:
        out.append(f"the seen file is from a run that collected fewer than {MIN_COLLECTED} tests")
    elif collected < on_disk:
        out.append(
            f"the run collected {collected} test(s), the test folder holds {on_disk} test function(s):"
            " a test file was left out"
        )
    if doc.get("args") not in (["tests"], ["api"]):
        out.append("the seen file is from a run of something other than the whole test root")
    if doc.get("python_files") != PYTHON_FILES:
        out.append("the seen file is from a run that collected test files by another pattern")
    for setting, default in (("python_functions", ["test"]), ("python_classes", ["Test"])):
        if doc.get(setting) != default:
            out.append(f"the seen file lacks the default pytest discovery pattern for {setting}")
    functions = doc.get("test_functions")
    if not isinstance(functions, list) or not functions or not all(isinstance(x, str) for x in functions):
        out.append("the seen file holds no inventory of tests started")
    elif expected and isinstance(collected, int) and collected >= on_disk:
        missing = sorted(expected.difference(functions))
        if missing:
            out.append(f"{len(missing)} test function(s) left out of the run, including {missing[0]}")
    issuers = doc.get("issuers")
    if not isinstance(issuers, list) or not all(isinstance(x, str) for x in issuers):
        out.append("the seen file holds no list of functions")
    return out


def test_exists(tests_root: Path, ref: str) -> bool:
    path, _, name = ref.partition("::")
    if not re.fullmatch(r"tests/(?:[\w-]+/)*[\w-]+\.py", path) or not re.fullmatch(
        r"test_\w+", name
    ):
        return False
    target = tests_root / path
    return (
        target.is_file()
        and re.search(rf"^def {name}\(", target.read_text(encoding="utf-8"), re.M) is not None
    )


def judge(
    scanner: ws.Scanner,
    doc: object,
    governed: frozenset[str],
    closure: dict[str, set[str]],
    baseline: dict[str, str],
    generic: list[Generic],
    tests_root: Path,
    fail_on_new: bool = FAIL_ON_NEW_SITES,
) -> tuple[list[str], str]:
    count, expected = test_functions_on_disk(tests_root / "tests") if tests_root else (0, set())
    problems = seen_problems(doc, count, expected)
    issuers = (
        doc.get("issuers", [])
        if isinstance(doc, dict) and isinstance(doc.get("issuers"), list)
        else []
    )
    seen = {str(i) for i in issuers}
    sites = governed_sites(scanner, governed, closure)
    # the pinned list of generic executors
    listed = {g.function for g in generic}
    for g in generic:
        fn = scanner.funcs.get(g.function)
        if fn is None or not (fn.forwards or fn.unresolved):
            problems.append(
                f"STALE generic executor {g.function}: it holds no such statement any more"
            )
        elif fn.executions != g.n:
            problems.append(
                f"generic executor {g.function}: it holds {fn.executions} execution call(s), the line"
                f" pins n={g.n}: a new statement in it is not covered by the guard"
            )
        if not test_exists(tests_root, g.test):
            problems.append(f"generic executor {g.function}: its test {g.test} does not exist")
    # the baseline, by kind
    plain = {k: v for k, v in baseline.items() if not v.startswith(("UNRESOLVED:", "UNOBSERVED:"))}
    base_unresolved = {k for k, v in baseline.items() if v.startswith("UNRESOLVED:")}
    base_unobserved = {k for k, v in baseline.items() if v.startswith("UNOBSERVED:")}
    not_seen = sorted(set(sites) - seen)
    new = [s for s in not_seen if s not in plain]
    for site in sorted(plain):
        if site in seen:
            problems.append(
                f"STALE baseline line {site}: a test run reaches it now, delete the line"
            )
        elif site not in sites:
            problems.append(f"STALE baseline line {site}: it is no governed write site any more")
    if fail_on_new:
        for site in new:
            problems.append(
                f"NEW {site} writes {', '.join(sorted(sites[site]))} and no test run reaches it:"
                " add the test that does"
            )
    for issuer in sorted(seen - set(sites)):
        problems.append(
            f"the run saw {issuer} write a governed table, the scanner lists it as no site"
        )
    unresolved = {
        i for i, fn in scanner.funcs.items() if fn.unresolved and i not in listed
    }
    for item in sorted(unresolved - base_unresolved):
        problems.append(f"UNRESOLVED {item}: a statement whose table the scanner cannot name")
    for item in sorted(base_unresolved - unresolved):
        problems.append(f"STALE baseline line {item}: it holds no unresolved statement any more")
    unobserved = unobserved_items(scanner, sites)
    for item in sorted(set(unobserved) - base_unobserved):
        problems.append(f"UNOBSERVED {item}: {unobserved[item]}")
    for item in sorted(base_unobserved - set(unobserved)):
        problems.append(f"STALE baseline line {item}: it is no unobserved write any more")
    if fail_on_new and (base_unresolved or base_unobserved):
        problems.append(
            "FAIL_ON_NEW_SITES cannot be on while the baseline holds an UNRESOLVED or UNOBSERVED line:"
            " resolve them first"
        )
    summary = (
        f"write sites: {len(sites)} governed site(s), {len(set(sites) & seen)} reached by the test run,"
        f" {len(new)} new, {len(plain)} in the baseline, {len(generic)} generic executor(s),"
        f" {len(unresolved)} unresolved, {len(unobserved)} unobserved"
    )
    return problems, summary


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check_write_sites.py <seen file>")
        return 2
    from check_write_inventory import build_schema  # noqa: PLC0415 - needs the API package

    from crewhub_loops.auth import write_catalogue as cat  # noqa: PLC0415

    problems: list[str] = []
    try:
        doc = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
        problems.append(f"the seen file {Path(argv[1]).name} is missing or damaged")
    try:
        baseline, bad_baseline = parse_baseline(read_lines(BASELINE))
        generic, bad_generic = parse_generic(read_lines(GENERIC))
    except (OSError, ValueError) as error:
        print(f"write sites: a pinned list cannot be read: {error}")
        return 1
    problems += bad_baseline + bad_generic
    assert BASELINE.name == "write-not-exercised-baseline.txt" and GENERIC.name == "write-generic-executors.txt"
    try:
        conn, _core, _owner = build_schema()
        governed = frozenset(cat.GOVERNED)
        scanner = ws.scan(ROOT / "services" / "api" / "src" / "crewhub_loops")
    except (OSError, SyntaxError, ValueError) as error:
        print(f"write sites: the source cannot be read: {type(error).__name__}")
        return 1
    found, summary = judge(
        scanner,
        doc,
        governed,
        trigger_closure(conn, governed),
        baseline,
        generic,
        ROOT / "services" / "api",
    )
    problems += found
    print(summary)
    for line in problems:
        print(f"  - {line}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
