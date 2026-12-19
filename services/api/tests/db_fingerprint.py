"""CL-878: the change detector of `src/crewhub_loops/db/`.

Every function, method, class attribute, decorator and module-level statement of EVERY `*.py` file under
`db/` has a fingerprint (a hash of its normalized AST: docstrings out, comments and line numbers
never in), and the list of the files is pinned too. `tests/db_fingerprints.json` holds them. A change
to `db/` that is not mirrored there fails `test_database_door.py`, and says which path and name.

To update the pins after a deliberate change to `db/`:

    cd services/api && uv run python tests/db_fingerprint.py --write

Commit the pin file with the change and say so in the PR: `services/` is on
`scripts/sensitive-paths.txt`, so the PR needs the coordinator's explicit word on both.
"""

import ast
import hashlib
import json
import sys
from pathlib import Path

API = Path(__file__).resolve().parent.parent
BASE = API / "src" / "crewhub_loops"
PINS = Path(__file__).resolve().parent / "db_fingerprints.json"


def _strip_docstring(node: ast.AST) -> None:
    """Take the docstring out of a function or class (once). A MODULE docstring stays: a file may read
    it (`__doc__`, the CLI help of drain.py), so a change to it is a change."""
    if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return
    body = node.body
    if (
        isinstance(body, list)
        and body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body.pop(0)
        if not body:
            body.append(ast.Pass())


def _hash(node: ast.AST) -> str:
    return hashlib.sha256(ast.dump(node, include_attributes=False).encode()).hexdigest()[:16]


def _label(st: ast.stmt) -> str:
    if isinstance(st, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return st.name
    if isinstance(st, ast.Assign):
        return "=".join(ast.unparse(t) for t in st.targets)
    if isinstance(st, ast.AnnAssign | ast.AugAssign):
        return ast.unparse(st.target)
    if isinstance(st, ast.Import | ast.ImportFrom):
        return "import " + ",".join(a.asname or a.name for a in st.names)
    return type(st).__name__ + ":" + ast.unparse(st).split("\n")[0][:40]


def _walk(body: list[ast.stmt], prefix: str, out: dict[str, str]) -> None:
    for st in body:
        key = prefix + _label(st)
        n = 2
        while key in out:  # a name defined twice (a property and its setter)
            key = f"{prefix}{_label(st)}#{n}"
            n += 1
        if isinstance(st, ast.ClassDef):
            head = ast.ClassDef(  # the class's own line: bases, keywords, decorators
                name=st.name,
                bases=st.bases,
                keywords=st.keywords,
                body=[ast.Pass()],
                decorator_list=st.decorator_list,
                type_params=getattr(st, "type_params", []),
            )
            out[key] = _hash(head)
            _walk(st.body, key + ".", out)
        else:
            out[key] = _hash(st)


def fingerprints(sources: dict[str, str]) -> dict[str, str]:
    """{`path::name`: hash} of the given files ({`db/x.py`: its text}), plus one `path::<file>` entry per file: the hash of the whole ordered module (module docstring
    included), so a reorder changes a pin as well."""
    out: dict[str, str] = {}
    for rel in sorted(sources):
        tree = ast.parse(sources[rel])
        for node in ast.walk(tree):
            _strip_docstring(node)  # (every function and class, once; the module's stays)
        part: dict[str, str] = {}
        _walk(tree.body, "", part)
        out.update({f"{rel}::{k}": v for k, v in part.items()})
        # the file's own entry: the ORDERED module (its statements and class members in order), so a
        # reorder that no per-name entry shows still changes a pin; the names above say what moved
        out[f"{rel}::<file>"] = _hash(tree)
    return out


def read_sources() -> dict[str, str]:
    return {
        p.relative_to(BASE).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted((BASE / "db").rglob("*.py"))
    }


def compare(now: dict[str, str], pinned: dict[str, str]) -> list[str]:
    """What differs, each line naming the path and the name."""
    lines = [f"CHANGED {k}" for k in sorted(now) if k in pinned and now[k] != pinned[k]]
    lines += [f"ADDED   {k}" for k in sorted(now) if k not in pinned]
    lines += [f"REMOVED {k}" for k in sorted(pinned) if k not in now]
    return lines


def explain(lines: list[str]) -> str:
    return (
        "src/crewhub_loops/db/ changed, and tests/db_fingerprints.json does not say so:\n  "
        + "\n  ".join(lines)
        + "\nA deliberate change: update the pins with `cd services/api && uv run python "
        "tests/db_fingerprint.py --write`, commit tests/db_fingerprints.json with it, and name both "
        "in the PR (services/ is on scripts/sensitive-paths.txt: the coordinator's word is needed)."
    )


def main(argv: list[str]) -> int:
    now = fingerprints(read_sources())
    if "--write" in argv:
        PINS.write_text(json.dumps(now, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {len(now)} pins to {PINS.name}")
        return 0
    diff = compare(now, json.loads(PINS.read_text(encoding="utf-8")))
    print(explain(diff) if diff else "db/ matches its pins")
    return 1 if diff else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
