"""CL-450: no log line, stderr line or SystemExit in the engine (the API and the desktop sidecar) is built from an exception's TEXT.

A traceback is class-only since CL-439, but a sentence our own code builds from `str(exc)` and logs on one line is not a traceback: an `OSError` carries a path, a `sqlite3` error an object name, a
`yaml.YAMLError` the offending line of a file, a `PluginError` the text of the error behind it. Inside an `except ... as exc` block a logging call, a `print(..., file=sys.stderr)` or a `SystemExit(...)` may
use the exception only as its class (`type(exc).__name__`) or, when the handler catches ONLY our own exception classes (`crewhub_loops.*`), as `exc.status` / `exc.code` / `exc.reason` / `exc.plugin`
(CL-451: `URLError.reason` is a foreign text, so on a foreign or unknown class those four are offences too). The few places that are provably ours, and the terminal commands, are listed with the reason.
KNOWN LIMITS (said plainly, CL-460/CL-461): this is a HEURISTIC for our own code, not a proof. It reads one file at a time, names an exception's origin from the imports and class statements it can see, and
looks only inside `except` handlers. It does not follow a value through a function call, a container, an attribute store, `getattr`, `exec`, a re-export from another module, an `__init__` that builds its own
message from an argument, or a logger that is called by another name than the ones listed. A spelling it cannot place counts as foreign (it errs towards an offence), but an unusual one can still slip through.
A reviewer still reads every log line a change adds."""

import ast
import re
from pathlib import Path

import pytest

from repo_files import files_in

ROOT = Path(__file__).resolve().parents[3]
FOLDERS = ("services/api/src", "apps/desktop/sidecar")
TERMINAL_ATTRIBUTES = (
    "status",
    "code",
    "reason",
    "plugin",
)  # ApiError status and code; PluginError reason and plugin
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
HANDLER_NAME = re.compile(r"\bexcept\b[^:]*\bas\s+\w+")
LOGGERS = ("log", "logger", "logging", "LOG", "_log")

# whole files: commands a person runs in a terminal (their stderr is the person's screen; the desktop never starts them)
TERMINAL_COMMANDS = {
    "services/api/src/crewhub_loops/auth/agents_cli.py",
    "services/api/src/crewhub_loops/auth/hosts_cli.py",
    "services/api/src/crewhub_loops/auth/users_cli.py",
    "services/api/src/crewhub_loops/auth/cli_common.py",
    "services/api/src/crewhub_loops/backup.py",
    "services/api/src/crewhub_loops/db/drain.py",
    "services/api/src/crewhub_loops/seed/features.py",  # prints `_safe(exc)`: names and kinds, never a value
}
# single calls, provably ours: the exception's text is built only from fixed text and values this program made
OURS = {
    # SchemaNewer (two integers and the version) and SocketPathError (our own paths; an OS error is named by class)
    ("services/api/src/crewhub_loops/serve.py", "log.error('%s', exc)"),
    # copydata.Failure / NoRoom: fixed sentences, class names, fixed folder names (CL-450 note, section B)
    ("apps/desktop/sidecar/entry.py", "print(f'copy-data: {exc}', file=sys.stderr)"),
    # keys.KeyError_: fixed sentences, no value
    ("apps/desktop/sidecar/entry.py", "SystemExit(f'sidecar: {exc}')"),
    # run_logged: the text of a SystemExit goes through the scrubbed stderr; the traceback is class-only
    ("apps/desktop/sidecar/entry.py", "print(stop.code, file=sys.stderr, flush=True)"),
    (
        "apps/desktop/sidecar/entry.py",
        "print(logscrub.safe_traceback(exc), file=sys.stderr, flush=True)",
    ),
}


def kind_of(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Attribute) and f.attr in LOG_METHODS:
        base = ast.unparse(f.value)
        if base in LOGGERS or base.endswith(("log", "logger")):
            return "log"
    if isinstance(f, ast.Name) and f.id == "print":
        if any(kw.arg == "file" and "stderr" in ast.unparse(kw.value) for kw in call.keywords):
            return "stderr"
    if isinstance(f, ast.Name) and f.id == "SystemExit":
        return "SystemExit"
    return None


def parents_of(root: ast.AST) -> dict[int, ast.AST]:
    return {id(child): node for node in ast.walk(root) for child in ast.iter_child_nodes(node)}


class Own:
    """What in ONE file is ours (CL-451). A name is one of our exception classes only when EVERY binding of it in the file is `from crewhub_loops... import X`, or its one binding is a class
    statement whose bases are ours or a builtin exception: a second binding (`from urllib.error import URLError as X`, an assignment, a parameter, a function) takes it away. A module alias is
    ours only when every binding of it is an `import crewhub_loops...` (`import urllib.error as crewhub_loops` is not)."""

    def __init__(self, tree: ast.AST) -> None:
        kinds: dict[str, list[str]] = {}
        self.origin: dict[
            str, str
        ] = {}  # `from crewhub_loops.x import PluginError as PE`: PE -> PluginError
        classes: dict[str, ast.ClassDef] = {}

        def bind(name: str, kind: str) -> None:
            kinds.setdefault(name, []).append(kind)

        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                ours = node.level == 0 and (node.module or "").split(".")[0] == "crewhub_loops"
                for alias in node.names:
                    bind(alias.asname or alias.name, "own" if ours else "other")
                    self.origin[alias.asname or alias.name] = alias.name
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    bind(alias.asname or root, "module" if root == "crewhub_loops" else "other")
            elif isinstance(node, ast.ClassDef):
                bind(node.name, "class")
                classes[node.name] = node
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                bind(node.name, "other")
            elif isinstance(node, ast.arg):
                bind(node.arg, "other")
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del):
                bind(node.id, "other")
            elif isinstance(node, ast.ExceptHandler) and node.name:
                bind(node.name, "other")
            elif isinstance(node, ast.MatchAs | ast.MatchStar) and node.name:  # `case X as Name`
                bind(node.name, "other")
            elif isinstance(node, ast.MatchMapping) and node.rest:
                bind(node.rest, "other")
        self.rebound = set(kinds)  # a builtin named here is no longer the builtin
        # `from crewhub_loops import errors as errmod` binds a MODULE (or a class: the file does not say), so such a name also roots a qualified `errmod.ApiError(...)`
        self.modules = {
            n for n, k in kinds.items() if set(k) in ({"module"}, {"own"}, {"module", "own"})
        }
        self.classes = {n for n, k in kinds.items() if set(k) == {"own"}}
        grew = True
        while (
            grew
        ):  # a class statement is ours when its bases are (the base may be another such class)
            grew = False
            for name, node in classes.items():
                if name not in self.classes and kinds[name] == ["class"] and node.bases:
                    if all(self.base_ok(b) for b in node.bases):
                        self.classes.add(name)
                        # a subclass of ours is checked like its base (`class MineError(ApiError)`): it resolves to the first base of ours
                        inherited = [r for b in node.bases if (r := self.resolve(b))]
                        if inherited:
                            self.origin[name] = inherited[0]
                        grew = True

    def base_ok(self, node: ast.AST) -> bool:
        if (
            isinstance(node, ast.Name)
            and node.id in {"Exception", "RuntimeError", "ValueError"}
            and node.id
            not in self.rebound  # `from urllib.error import URLError as ValueError` is not the builtin
        ):
            return True
        return self.ours(node)

    def ours(self, node: ast.AST | None) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.classes
        if isinstance(node, ast.Attribute):
            root: ast.AST = node
            while isinstance(root, ast.Attribute):
                root = root.value
            return isinstance(root, ast.Name) and root.id in self.modules
        return False

    def resolve(self, func: ast.AST) -> str | None:
        """The class a constructor call names, under its own name even when it is aliased (`PluginError as PE`) or qualified (`crewhub_loops.errors.ApiError`); None when it is not ours."""
        if not self.ours(func):
            return None
        if isinstance(func, ast.Name):
            return self.origin.get(func.id, func.id)
        return func.attr if isinstance(func, ast.Attribute) else None


def catches_only_ours(handler: ast.ExceptHandler, own: Own) -> bool:
    """`except ApiError`, `except (ApiError, PluginError)`, `except crewhub_loops.x.Y`: every class named is ours. A bare `except:`, `Exception`, a builtin, a library class or a name that is
    not provably ours is not."""
    if handler.type is None:
        return False
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return bool(kinds) and all(own.ours(k) for k in kinds)


def is_source(node: ast.AST, names: set[str]) -> bool:
    """A use of the caught exception: its name, or the current exception fetched by `sys.exception()` / `sys.exc_info()` (always foreign: nothing says what it is)."""
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr in ("exception", "exc_info"):
            return isinstance(f.value, ast.Name) and f.value.id == "sys"
        return isinstance(f, ast.Name) and f.id == "exc_info"
    return False


def text_uses(
    expr: ast.AST, names: set[str], parents: dict[int, ast.AST], terminal_ok: bool = False
) -> bool:
    """Does `expr` use one of `names` other than as its class (`type(e).__name__`, `e.__class__.__name__`) or as the
    terminal `e.status` / `e.code` / `e.reason` / `e.plugin` (fixed words our own code sets)? Any other attribute chain (`e.code.args`, `e.args`) or a bare use counts."""
    for node in ast.walk(expr):
        if not is_source(node, names):
            continue
        up = parents.get(id(node))
        up2 = parents.get(id(up)) if up is not None else None
        if (
            isinstance(up, ast.Call)
            and up.func is not node
            and isinstance(up.func, ast.Name)
            and up.func.id == "type"
        ):
            if isinstance(up2, ast.Attribute) and up2.attr in ("__name__", "__qualname__"):
                continue
        if isinstance(up, ast.Attribute) and up.value is node:
            if (
                up.attr == "__class__"
                and isinstance(up2, ast.Attribute)
                and up2.attr in ("__name__", "__qualname__")
            ):
                continue
            if (
                terminal_ok
                and up.attr in TERMINAL_ATTRIBUTES
                and not isinstance(up2, ast.Attribute)
            ):
                continue
        return True
    return False


def offences(path: Path) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    source = path.read_text()
    # CL-466: parsing the 300 files is most of the scan. A name that carries an exception's text comes only from `except ... as name` or from `sys.exception()` / `sys.exc_info()` / `exc_info()`: a file with
    # neither has nothing to report, so it is never parsed.
    if not (HANDLER_NAME.search(source) or "exc_info" in source or "sys.exception" in source):
        return found
    tree = ast.parse(source)
    handlers = [n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler)]
    if not handlers:  # nothing is checked outside an `except` block (CL-466: most files have none, and the rest need only their handlers' parents)
        return found
    parents: dict[int, ast.AST] = {}
    for handler in handlers:
        parents.update(parents_of(handler))
    own = Own(tree)
    for handler in handlers:
        # names that carry the exception's text: assigned (also through one another) from a use of it
        ok = catches_only_ours(
            handler, own
        )  # the terminal attributes are fixed words only on our own classes
        tainted: set[str] = {str(handler.name)} if handler.name else set()
        grew = True
        while grew:
            grew = False
            for node in ast.walk(handler):
                targets: list[ast.expr] = []
                value: ast.AST | None = None
                if isinstance(node, ast.Assign):
                    targets, value = list(node.targets), node.value
                elif isinstance(node, ast.AnnAssign | ast.AugAssign):
                    targets, value = [node.target], node.value
                if value is not None and text_uses(value, tainted, parents, ok):
                    for target in targets:
                        for name in ast.walk(target):
                            if isinstance(name, ast.Name) and name.id not in tainted:
                                tainted.add(name.id)
                                grew = True
        for call in (n for n in ast.walk(handler) if isinstance(n, ast.Call) and kind_of(n)):
            args = list(call.args) + [
                kw.value
                for kw in call.keywords
                if kw.arg not in ("exc_info", "file", "flush", "extra")
            ]
            if any(text_uses(arg, tainted, parents, ok) for arg in args):
                found.append((call.lineno, ast.unparse(call)))
        # building one of OUR exceptions with a TERMINAL attribute (`reason=`, `plugin=`, `code=`, `status=`; ApiError's first argument is its code) taken from the caught exception's text hands that
        # text on as if it were a fixed word: the wrapper's `.reason` is later logged as exempt
        for call in (
            n
            for n in ast.walk(handler)
            if isinstance(n, ast.Call)
            and (own.resolve(n.func) or "").endswith(("Error", "Exception"))
        ):
            args = [kw.value for kw in call.keywords if kw.arg in TERMINAL_ATTRIBUTES]
            if own.resolve(call.func) == "ApiError" and call.args:
                args.append(call.args[0])
            if any(text_uses(arg, tainted, parents, ok) for arg in args):
                found.append((call.lineno, ast.unparse(call)))
    return sorted(set(found))


# CL-466: not all files in one test (that took 250 ms); the files are listed when this module is collected. CL-923: spread over twenty tests, not one test per file: pytest itself
# cost more than the reading. A fault is named by its file and line, as before.
PARTS = 20
SOURCES = sorted(
    path.relative_to(ROOT).as_posix()
    for folder in FOLDERS
    for path in files_in(ROOT / folder)
    if path.relative_to(ROOT).as_posix() not in TERMINAL_COMMANDS
)


@pytest.mark.parametrize("part", range(PARTS))
def test_no_log_sentence_is_built_from_an_exceptions_text(part: int) -> None:
    assert SOURCES
    bad = [
        f"{relative}:{line}: {snippet[:110]}"
        for relative in SOURCES[part::PARTS]
        for line, snippet in offences(ROOT / relative)
        if not any(relative == f and snippet.startswith(s) for f, s in OURS)
    ]
    assert not bad, (
        "a sentence built from an exception's text (use type(exc).__name__):\n" + "\n".join(bad)
    )


def test_the_scan_finds_what_it_is_meant_to_find(tmp_path: Path) -> None:
    sample = tmp_path / "x.py"
    sample.write_text(
        "import sys; from crewhub_loops.errors import ApiError; from urllib.error import URLError\n"
        "def f(log):\n"
        "    try:\n        pass\n"
        "    except OSError as exc:\n"
        "        log.error('a %s', exc)\n"  # 6
        "        log.error('b %s', type(exc).__name__)\n"  # fine
        "        log.warning('c %s', type(exc).__name__)\n"  # fine
        "        print(f'd {exc}', file=sys.stderr)\n"  # 9
        "        raise SystemExit(f'e {exc}')\n"  # 10
        "        log.error('f %s', exc.__class__.__name__)\n"  # fine
        "    except Exception as err:\n"
        "        message = str(err)\n"
        "        log.error('g %s', message)\n"  # 14: a variable assigned from str(err)
        "    except Exception as error:\n"
        "        log.error('h %s', error.code.args)\n"  # 16: a longer attribute chain
        "    except ValueError as bad:\n"
        "        again = f'{bad}'\n"
        "        more = again + 'x'\n"
        "        log.error('i %s', more)\n"  # 20: through two variables
        "        log.error('j %s', bad.args)\n"  # 21
        "        text = '%s' % bad.args[0]\n"
        "        log.error(text)\n"  # 23
        "    except ApiError as ours:\n"
        "        log.warning('k %s %s', ours.status, ours.code)\n"  # fine: our own class
        "    except URLError as foreign:\n"
        "        log.warning('l %s', foreign.reason)\n"  # 27: URLError.reason is foreign text
        "    except Exception as unknown:\n"
        "        log.error('m %s', unknown.code)\n"  # 29: an unplaced class
        "    except (ApiError, URLError) as mixed:\n"
        "        log.error('n %s', mixed.plugin)\n"  # 31: one foreign class in the tuple
    )
    assert [line for line, _ in offences(sample)] == [6, 9, 10, 14, 16, 20, 21, 23, 27, 29, 31]


def test_an_own_class_is_one_never_rebound_a_bare_handler_is_foreign_and_a_wrapper_hands_the_text_on(
    tmp_path: Path,
) -> None:
    """CL-451 (outside review round 1): the probes that got through. Each sample is a file of its own; the expected lines are the offences."""

    def lines_of(name: str, code: str) -> list[int]:
        sample = tmp_path / name
        sample.write_text(code)
        return [line for line, _ in offences(sample)]

    # 1 a name imported from us and then rebound to a foreign class is not ours; neither is a module alias with a foreign path
    assert lines_of(
        "shadow.py",
        "from crewhub_loops.plugins.errors import PluginError\n"
        "from urllib.error import URLError as PluginError\n"
        "def f(log):\n"
        "    try:\n        pass\n"
        "    except PluginError as exc:\n"
        "        log.error('%s', exc.reason)\n",  # 7
    ) == [7]
    assert lines_of(
        "alias.py",
        "import urllib.error as crewhub_loops\n"
        "def f(log):\n"
        "    try:\n        pass\n"
        "    except crewhub_loops.URLError as exc:\n"
        "        log.error('%s', exc.reason)\n",  # 6
    ) == [6]
    assert lines_of(
        "param.py",
        "from crewhub_loops.plugins.errors import PluginError\n"
        "def f(log, PluginError):\n"  # a parameter of the same name
        "    try:\n        pass\n"
        "    except PluginError as exc:\n"
        "        log.error('%s', exc.reason)\n",  # 6
    ) == [6]
    # ... while the honest forms stay fine: a class imported once (twice from us is still ours), a class of ours defined here, a module path of ours
    assert (
        lines_of(
            "fine.py",
            "import crewhub_loops.plugins.errors\n"
            "from crewhub_loops.plugins.errors import PluginError\n"
            "class Mine(PluginError):\n    pass\n"
            "def f(log):\n"
            "    try:\n        pass\n"
            "    except PluginError as a:\n"
            "        log.error('%s', a.reason)\n"
            "    except Mine as b:\n"
            "        log.error('%s', b.reason)\n"
            "    except crewhub_loops.plugins.errors.PluginError as c:\n"
            "        log.error('%s', c.reason)\n",
        )
        == []
    )
    # 2 a bare handler and the current exception fetched by sys are foreign; wrapping a foreign text in one of ours is an offence at the wrapping
    assert lines_of(
        "bare.py",
        "import sys\n"
        "def f(log):\n"
        "    try:\n        pass\n"
        "    except:\n"
        "        log.error('%s', sys.exception().reason)\n"  # 6
        "    try:\n        pass\n"
        "    except Exception:\n"
        "        log.error('%s', sys.exc_info()[1])\n",  # 10
    ) == [6, 10]
    assert lines_of(
        "wrap.py",
        "from crewhub_loops.plugins.errors import PluginError\n"
        "from urllib.error import URLError\n"
        "def f(log):\n"
        "    try:\n"
        "        try:\n            pass\n"
        "        except URLError as foreign:\n"
        "            raise PluginError('x', reason=str(foreign))\n"  # 8
        "    except PluginError as wrapped:\n"
        "        log.error('%s', wrapped.reason)\n",  # fine: ours; the wrapping above is the offence
    ) == [8]


def test_a_shadowed_builtin_and_a_pattern_capture_are_not_ours_an_alias_and_a_qualified_constructor_are_still_checked(
    tmp_path: Path,
) -> None:
    """CL-460 (outside review round 2 of CL-451): spellings by which our own code could disguise a foreign exception."""

    def lines_of(name: str, code: str) -> list[int]:
        sample = tmp_path / name
        sample.write_text(code)
        return [line for line, _ in offences(sample)]

    # 1 `URLError as ValueError` is not the builtin, so a class built on it is not ours; a `case X as Name` capture rebinds the name
    assert lines_of(
        "builtin.py",
        "from urllib.error import URLError as ValueError\n"
        "class Mine(ValueError):\n    pass\n"
        "def f(log):\n"
        "    try:\n        pass\n"
        "    except Mine as exc:\n"
        "        log.error('%s', exc.reason)\n",  # 8
    ) == [8]
    assert lines_of(
        "match.py",
        "from crewhub_loops.plugins.errors import PluginError\n"
        "def g(x):\n"
        "    match x:\n"
        "        case 1 as PluginError:\n            pass\n"
        "def f(log):\n"
        "    try:\n        pass\n"
        "    except PluginError as exc:\n"
        "        log.error('%s', exc.reason)\n",  # 10
    ) == [10]
    assert (
        lines_of(  # the unshadowed builtin base stays fine
            "plain.py",
            "class Mine(ValueError):\n    pass\n"
            "def f(log):\n"
            "    try:\n        pass\n"
            "    except Mine as exc:\n"
            "        log.error('%s', exc.reason)\n",
        )
        == []
    )
    # 2 a constructor under an alias, and a qualified one, still hand a foreign text on when it fills a terminal attribute
    assert lines_of(
        "alias_call.py",
        "import crewhub_loops.errors\n"
        "from crewhub_loops.plugins.errors import PluginError as PE\n"
        "from urllib.error import URLError\n"
        "def f():\n"
        "    try:\n        pass\n"
        "    except URLError as foreign:\n"
        "        raise PE('x', reason=str(foreign))\n"  # 8
        "    try:\n        pass\n"
        "    except URLError as foreign:\n"
        "        raise crewhub_loops.errors.ApiError(str(foreign), 'x')\n",  # 12
    ) == [8, 12]


def test_a_module_alias_of_ours_and_a_subclass_of_ours_are_checked_like_the_plain_forms(
    tmp_path: Path,
) -> None:
    """CL-460 (outside review round 1): the natural spellings `from crewhub_loops import errors as errmod` and `class MineError(ApiError)`."""

    def lines_of(name: str, code: str) -> list[int]:
        sample = tmp_path / name
        sample.write_text(code)
        return [line for line, _ in offences(sample)]

    assert lines_of(
        "modalias.py",
        "from crewhub_loops import errors as errmod\n"
        "from urllib.error import URLError\n"
        "def f():\n"
        "    try:\n        pass\n"
        "    except URLError as foreign:\n"
        "        raise errmod.ApiError(str(foreign), 'x')\n"  # 7
        "    try:\n        pass\n"
        "    except URLError as foreign:\n"
        "        raise errmod.PluginError('x', reason=str(foreign))\n",  # 11
    ) == [7, 11]
    assert lines_of(
        "subclass.py",
        "from crewhub_loops.errors import ApiError\n"
        "from crewhub_loops.plugins.errors import PluginError\n"
        "from urllib.error import URLError\n"
        "class MineError(ApiError):\n    pass\n"
        "class Refused(PluginError):\n    pass\n"  # a name that does not end in Error
        "def f():\n"
        "    try:\n        pass\n"
        "    except URLError as foreign:\n"
        "        raise MineError(str(foreign), 'x')\n"  # 12: ApiError's first argument is its code
        "    try:\n        pass\n"
        "    except URLError as foreign:\n"
        "        raise Refused('x', reason=str(foreign))\n",  # 16
    ) == [12, 16]
