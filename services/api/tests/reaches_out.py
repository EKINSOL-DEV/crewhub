"""Which function reaches past the database: it makes, changes or removes a file, starts a program, opens a port or asks another
computer. `unmarked(source)` gives every such function that does not call `fault_record.outside()` itself, before the first of
those calls. Read from the text alone; a function handed over is seen where it is named.

It does NOT see everything. Not seen: `a.open` handed over without a call (nobody can tell whether it is for writing), and a name
that is put together while running, such as `getattr(a, "un" + "link")`. Whoever writes one of those calls `outside()` before it."""

import ast
import re
from functools import lru_cache

_BY_MODULE = {
    "asyncio": "create_subprocess_exec create_subprocess_shell open_connection open_unix_connection start_server"
    " start_unix_server",
    "http.client": "HTTPConnection HTTPSConnection",
    "httpx": "AsyncClient Client delete get head patch post put request stream",
    "os": "execv execve fork ftruncate link makedirs mkdir mkfifo popen posix_spawn posix_spawnp remove removedirs rename"
    " renames replace rmdir startfile symlink system truncate unlink write",
    "shutil": "copy copy2 copyfile copyfileobj copytree make_archive move rmtree unpack_archive",
    "smtplib": "SMTP SMTP_SSL",
    "socket": "create_connection create_server socket",
    "sqlite3": "connect",
    "subprocess": "Popen call check_call check_output getoutput getstatusoutput run",
    "tempfile": "NamedTemporaryFile SpooledTemporaryFile TemporaryDirectory TemporaryFile mkdtemp mkstemp",
    "urllib.request": "build_opener urlopen urlretrieve",
}
_NAMES = {f"{module}.{name}" for module, names in _BY_MODULE.items() for name in names.split()}
_PATH = set("hardlink_to mkdir rename rmdir symlink_to unlink write_bytes write_text".split())
# Named without a call: `run_sync(a.unlink)`. Not `a.open`: nobody can tell what it is opened for.
_HANDED = _PATH | {"replace", "touch"}
_ROADS = set(
    "threading.Thread threading.Timer _thread.start_new_thread concurrent.futures.ThreadPoolExecutor"
    " concurrent.futures.ProcessPoolExecutor multiprocessing.Process multiprocessing.Pool asyncio.create_task"
    " asyncio.ensure_future asyncio.TaskGroup anyio.create_task_group fastapi.BackgroundTasks"
    " starlette.background.BackgroundTask starlette.background.BackgroundTasks crewhub_loops.shutdown.process_pool".split()
)
_ROAD = set(
    "add_task call_at call_later create_task run_in_executor start_daemon start_soon".split()
)
_MAYBE_ROAD = re.compile(
    rb"Thread|\bTimer\b|Executor|multiprocessing|process_pool|TaskGroup|task_group|BackgroundTask|ensure_future"
    rb"|\b(?:add_task|call_at|call_later|create_task|run_in_executor|start_daemon|start_soon)\("
)
_WRITE_FLAGS = ("O_CREAT", "O_WRONLY", "O_RDWR", "O_TRUNC", "O_APPEND")
_MARK = "crewhub_loops.fault_record.outside"
_MAYBE = re.compile(  # a file without any of these cannot reach out: it is not parsed
    rb"\b(?:import|from) (?:os|shutil|socket|subprocess|tempfile|httpx|http|urllib|smtplib)\b|sqlite3\.connect|asyncio\.(?:c|o|s)"
    rb"|\.(?:hardlink_to|mkdir|rename|rmdir|symlink_to|touch|unlink|write_bytes|write_text)\b|\bopen\("
    rb"|\.replace\b(?!\()"
)


def _writes(mode: ast.expr | None) -> bool:
    return isinstance(mode, ast.Constant) and bool(set("wax+") & set(str(mode.value)))


class _Scan:
    def __init__(self, tree: ast.Module) -> None:
        self.names: dict[str, str] = {}
        self.texts: dict[str, str] = {}  # a name of the module and what is put in it
        self.roads: set[str] = set()
        self.called: set[int] = set()  # the names that are called, by the id of their node
        self.found: dict[str, list[tuple[int, bool]]] = {}  # function -> (line, it is the mark)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    self.names[a.asname or a.name.split(".")[0]] = (
                        a.name if a.asname else a.name.split(".")[0]
                    )
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                for a in node.names:
                    self.names[a.asname or a.name] = f"{node.module}.{a.name}"
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                self.texts[name] = self.texts.get(name, "") + ast.unparse(node.value)
        for (
            node
        ) in tree.body:  # `_RUN = subprocess.run`: a call of `_RUN` counts, the line does not
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                full = self.full(node.value)
                if full in _NAMES:
                    self.names[node.targets[0].id] = full
                    continue
            self.visit(node, "")

    def full(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return self.names.get(node.id, "")
        if isinstance(node, ast.Attribute):
            before = self.full(node.value)
            return f"{before}.{node.attr}" if before else ""
        return ""

    def opens(self, node: ast.Call) -> bool:
        """`open` for writing in its forms, `os.open` unless it only reads, and the methods of a path."""
        full, args = self.full(node.func), node.args
        named = {k.arg: k.value for k in node.keywords}
        if full == "os.open":
            text = " ".join(ast.unparse(a) for a in [*args[1:], *named.values()])
            text += "".join(self.texts.get(n, "") for n in re.findall(r"\w+", text))
            return "O_RDONLY" not in text or any(flag in text for flag in _WRITE_FLAGS)
        if isinstance(node.func, ast.Name) and node.func.id == "open" and not full:
            mode = named.get("mode") or (args[1] if len(args) > 1 else None)
            return mode is not None and (_writes(mode) or not isinstance(mode, ast.Constant))
        if (
            not isinstance(node.func, ast.Attribute)
            or full in _NAMES
            or full.startswith(("os.", "shutil."))
        ):
            return False
        name = node.func.attr
        if name == "open":
            return any(_writes(mode) for mode in [*args[:2], named.get("mode")])
        # one argument: a path's `replace` (a text's has two); none: a path's `touch`
        return (
            name in _PATH
            or (name == "replace" and len(args) == 1 and not named)
            or (name == "touch" and not args)
        )

    def visit(self, node: ast.AST, where: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            inner = f"{where}.{node.name}" if where else node.name
            for child in node.decorator_list:
                self.visit(child, where)
            if not isinstance(node, ast.ClassDef):
                for default in [*node.args.defaults, *node.args.kw_defaults]:
                    if default is not None:
                        self.visit(default, inner)
            for child in node.body:
                self.visit(child, inner)
            return
        if isinstance(node, ast.AnnAssign):  # the type is no use of the name
            if node.value is not None:
                self.visit(node.value, where)
            return
        full = self.full(node)
        if full in _ROADS or (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _ROAD
        ):
            self.roads.add(where or "<module>")
        if isinstance(node, ast.Call):
            self.called.add(id(node.func))
        elif isinstance(node, ast.Attribute) and id(node) not in self.called:
            if node.attr in _HANDED and full not in _NAMES and isinstance(node.ctx, ast.Load):
                self.found.setdefault(where, []).append((node.lineno, False))
        if isinstance(node, ast.Call) and self.full(node.func) == _MARK:
            self.found.setdefault(where, []).append((node.lineno, True))
        elif full in _NAMES or (isinstance(node, ast.Call) and self.opens(node)):
            self.found.setdefault(where, []).append((node.lineno, False))
        for child in ast.iter_child_nodes(node):
            self.visit(child, where)


@lru_cache(maxsize=1)
def _scan(source: bytes) -> _Scan:
    """`unmarked` and `roads` ask about the same file, one after the other."""
    return _Scan(ast.parse(source))


def unmarked(source: bytes) -> set[str]:
    if not _MAYBE.search(source):
        return set()
    out = set()
    for where, lines in _scan(source).found.items():
        reaches = min((line for line, mark in lines if not mark), default=None)
        marks = min((line for line, mark in lines if mark), default=None)
        if reaches is not None and (marks is None or marks > reaches):
            out.add(where or "<module>")
    return out


def roads(source: bytes) -> set[str]:
    """The functions that start work in another thread or task."""
    return _scan(source).roads if _MAYBE_ROAD.search(source) else set()
