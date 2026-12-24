"""CL-853: who can reach a function that writes? Text and AST; nothing runs.

It answers "is there a road from a caller to this writer", and errs to YES. It starts at the
writers and goes UP: every place that names a function is a possible caller of it.

- a plain name counts when its module defines or imports it (an import inside a function too);
- `module.name` counts when `module` is that module; `self.name` for that class and its relatives;
  `anything.name` for a METHOD of that name of any class: the object behind it is not known;
- `Depends(f)` belongs to the route that has it, `__exit__` and `__call__` to who names the class.

It understands a plain call and a `Depends`, no more. Every other use of a function that writes (it
is stored, handed on, given back, decorated) is red, and so is a module used as a value and a road
that ends in a function which nobody calls. The way out is a line in `KNOWN`, with who calls it and
why: a person looks. Please teach this file no further ways to pass a function on.

It reads the text of the code and does not replace a review.
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Iterable

import write_scan as ws

# These run a function they are given, or only ask its name: who hands it over is on the road.
RUNNERS = frozenset({"run_in_threadpool", "run_sync", "str"})
# A route's own decorator leaves the function what it is.
PASSIVE = frozenset({"post", "put", "patch", "delete"})
NESTED = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda


# Only the server itself starts these, at its start or on a thread of its own: no request goes
# through them, so a road up ends here. Their names are common ones (`execute`, `open`, `_run`).
STARTS: dict[str, str] = {
    "api/main.py::create_app.<locals>.lifespan": "the server's start and stop",
    "watchdog/runner.py::Watchdog._run": "the thread of the watchdog",
    "plugins/loader.py::PluginLifecycle.open": "the server's start, called by its lifespan",
}
# Who names each of them, and by which word before the dot ("": none). Another caller is red.
STARTED_BY: dict[str, tuple[str, str]] = {
    "api/main.py::create_app.<locals>.lifespan": ("", "api/main.py::create_app"),
    "watchdog/runner.py::Watchdog._run": ("watchdog", "watchdog/runner.py::Watchdog.__init__"),
    "plugins/loader.py::PluginLifecycle.open": (
        "lifecycle",
        "api/main.py::create_app.<locals>.lifespan",
    ),
}

# A place where a function that writes is used in another way than by a call:
# place -> (the table it is stored in, or "", who reads that table, why this is right). A reader
# with "(names only)" never calls what is in it.
# A person looked. A line that is not needed any more is red, and so is another reader.
# fmt: off
KNOWN: dict[str, tuple[str, tuple[str, ...], str]] = {
    "domain/feature_switch.py handed to _settings_of": ("ADAPTERS", ("domain/feature_switch.py::switch",), "the function it makes is kept in that table, and only the switch of a feature takes it out"),
    "domain/owner_requests.py handed to Adapter": ("ADAPTERS", ("domain/owner_requests.py::submit", "domain/owner_requests.py::execute", "domain/owner_requests.py::_differences (names only)"), "the steps of a request that the owner confirms: submit prepares it, execute carries it out, _differences only compares the names"),
    "domain/project_links.py handed to _write": ("", (), "it runs the change at once and keeps nothing, so only the function that hands it over can start it"),
    "decorated by delegated_write": ("", (), "it checks the permission and then runs the function under the same name, so whoever calls that name is found already"),
    "decorated by judged_in_route": ("", (), "it only puts a mark on the route and gives the same function back"),
}
# fmt: on


class Reach:
    def __init__(
        self, scanner: ws.Scanner, known: dict[str, tuple[str, tuple[str, ...], str]] | None = None
    ) -> None:
        self.sc = scanner
        self.known = known or {}
        self.names: dict[str, list[tuple[ws.Fn, ast.AST]]] = defaultdict(list)
        self.shown: dict[str, set[str]] = defaultdict(set)  # name -> functions it annotates
        self.quoted: dict[str, set[str]] = defaultdict(set)  # the same, but written as a text
        self.texts: list[str] = []  # an annotation with a `Depends` in a text
        self.unit_of: dict[int, ws.Fn] = {}
        self.at_start: set[str] = set()  # a module calls it while it is imported
        self.parent: dict[int, ast.AST] = {  # also of defaults and annotations
            id(child): node
            for tree in scanner.trees.values()
            for node in ast.walk(tree)
            for child in ast.iter_child_nodes(node)
        }
        self.classes: set[str] = set()
        self.bases: dict[str, set[str]] = defaultdict(set)
        for tree in scanner.trees.values():
            for n in ast.walk(tree):
                if isinstance(n, ast.ClassDef):
                    for base in n.bases:
                        self.bases[n.name] |= {
                            x.id if isinstance(x, ast.Name) else x.attr
                            for x in ast.walk(base)
                            if isinstance(x, ast.Name | ast.Attribute)
                        }
                    self.classes.add(n.name)
        self.aliases = self._aliases()
        for unit in scanner.funcs.values():
            for root in unit.nodes:
                self.unit_of[id(root)] = unit
        for unit in scanner.funcs.values():
            for root in unit.nodes:
                for node in ws.own(root):
                    self._name(unit, node)
                if isinstance(root, ast.FunctionDef | ast.AsyncFunctionDef):
                    every = [*root.args.posonlyargs, *root.args.args, *root.args.kwonlyargs]
                    every += [x for x in (root.args.vararg, root.args.kwarg) if x]
                    given = [*root.args.defaults, *root.args.kw_defaults]
                    given += [a.annotation for a in every]
                    makes = any("Depends()" in ast.unparse(x) for x in given if x)
                    for note in [a.annotation for a in every if a.annotation]:
                        for node in ast.walk(note):
                            label = getattr(node, "id", None) or getattr(node, "attr", None)
                            if label:
                                self.shown[label].add(unit.ident)
                            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                                if "Depends" in node.value:
                                    self.texts.append(f"{unit.ident} has a Depends in a text")
                                for word in re.findall(r"\w+", node.value):
                                    self.quoted[word].add(f"{unit.ident} has {word} as a text")
                            if makes or self._in_call(node, note):
                                self._name(unit, node)
        self.lost: dict[str, set[str]] = defaultdict(set)
        self._memo: dict[str, set[str]] = {}
        self.used: set[str] = set()  # of `known`

    def _name(self, unit: ws.Fn, node: ast.AST) -> None:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            self.names[node.id].append((unit, node))
        elif isinstance(node, ast.Attribute):
            if isinstance(node.ctx, ast.Load):
                self.names[node.attr].append((unit, node))
        elif isinstance(node, ast.Call):
            called = getattr(node.func, "id", "") or getattr(node.func, "attr", "")
            texts = node.args[1:2] if called == "getattr" else []
            for named in texts:
                if isinstance(named, ast.Constant) and isinstance(named.value, str):
                    self.names[named.value.rpartition(".")[2]].append((unit, node))

    def _in_call(self, node: ast.AST, top: ast.AST) -> bool:
        while node is not top:
            node = self.parent.get(id(node), top)
            if isinstance(node, ast.Call):
                return True
        return False

    def blind(self) -> list[str]:
        """What this reading cannot follow anywhere: a module of the package used as a value, a
        function looked up by a computed name, and an import by a computed name."""
        out = list(self.texts)
        for unit in self.sc.funcs.values():
            made: dict[str, str] = {}  # name -> what an import in this function gives it
            for root in unit.nodes:
                for node in ws.own(root):
                    if isinstance(node, ast.Import | ast.ImportFrom):
                        for a in node.names:
                            name, given = a.asname or a.name, ast.unparse(node).split(" import ")[0]
                            given = f"{given} {a.name}"
                            if "crewhub_loops" in made.setdefault(name, given) + given:
                                if made[name] != given:
                                    out.append(f"{unit.ident} has two imports of the name {name}")
                    at = f"{unit.ident}:{getattr(node, 'lineno', 0)}"
                    parent = self.parent.get(id(node))
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                        bound = self._bound(unit, node.id)
                        if (
                            bound is not None
                            and bound[0] != "?"
                            and not isinstance(parent, ast.Attribute)
                            and (bound[1] is None or f"{bound[0]}/{bound[1]}.py" in self.sc.trees)
                        ):
                            out.append(f"{at} the module {node.id} as a value")
                    if (
                        isinstance(node, ast.Call)
                        and "import_module" in ast.unparse(node.func)
                        and node.args
                        and "crewhub_loops" in ast.unparse(node.args[0])
                    ):
                        out.append(f"{at} imports by a text")
                    if isinstance(node, ast.Attribute) and node.attr == "__dict__":
                        base = node.value.id if isinstance(node.value, ast.Name) else ""
                        bound = self._bound(unit, base)
                        if bound and f"{bound[0]}/{bound[1] or ''}.py" in self.sc.trees:
                            out.append(f"{at} reads the names of the module {base}")
                    if isinstance(node, ast.Import) and any(
                        a.name.startswith("crewhub_loops.") and not a.asname for a in node.names
                    ):
                        out.append(f"{at} imports a module without a name for it")
                    if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
                        out.append(f"{at} imports everything")
                    elif (
                        isinstance(node, ast.Attribute)
                        and f"{getattr(node.value, 'id', '')}.{node.attr}" == "sys.modules"
                        and isinstance(parent, ast.Subscript)
                        and isinstance(parent.ctx, ast.Load)
                        and not self._only_asks(parent)
                    ):
                        out.append(f"{at} reads sys.modules")
                    elif isinstance(node, ast.Call):
                        called = getattr(node.func, "id", None) or getattr(node.func, "attr", "")
                        if called in ("attrgetter", "methodcaller") or getattr(
                            node.func, "id", ""
                        ) in ("eval", "exec", "globals", "vars"):
                            out.append(f"{at} uses {called}()")
                        literal = len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                        if called == "getattr" and not literal and isinstance(parent, ast.Call):
                            if parent.func is node:
                                out.append(f"{at} calls getattr(..., a computed name)")
                        elif called in ("import_module", "__import__") and not (
                            node.args and isinstance(node.args[0], ast.Constant)
                        ):
                            out.append(f"{at} imports a computed name")
        return sorted(out)

    def _only_asks(self, node: ast.AST) -> bool:
        call = self.parent.get(id(node))
        return isinstance(call, ast.Call) and getattr(call.func, "id", "") in ("hasattr", "delattr")

    def _aliases(self) -> dict[str, set[str]]:
        """name -> the other names an `import ... as` gives it."""
        out: dict[str, set[str]] = defaultdict(set)
        for tree in self.sc.trees.values():
            for node in ast.walk(tree):
                if isinstance(node, ast.alias) and node.asname and node.asname != node.name:
                    out[node.name.rpartition(".")[2]].add(node.asname)
        for names in out.values():  # and the names that one gets further on
            todo = list(names)
            while todo:
                for more in out.get(todo.pop(), set()) - names:
                    names.add(more)
                    todo.append(more)
        return out

    # -- does this place name that function? ----------------------------------------------------

    def _bound(self, unit: ws.Fn, name: str) -> tuple[str, str | None] | None:
        found = self.sc._local_import(unit.module, name, unit)
        return found or self.sc.imports.get(unit.module, {}).get(name)

    def _names(self, unit: ws.Fn, node: ast.AST, target: ws.Fn, name: str) -> bool:
        module = target.module.removesuffix(".py")
        inner = ".<locals>." in target.name and not target.cls
        if inner and not isinstance(node, ast.Name):
            return False
        if isinstance(node, ast.Name):
            if inner:  # a function inside another: only that one knows its name
                over = target.parent.ident if target.parent else ""
                return unit.ident == over or unit.ident.startswith(over + ".<locals>.")
            bound = self._bound(unit, node.id)
            if bound is None:
                return unit.module == target.module
            for _ in range(9):  # a module that passes it on, maybe under another name
                there = self.sc.imports.get(f"{bound[0]}.py", {})
                if bound[1] is None or f"{bound[0]}.py::{bound[1]}" in self.sc.funcs:
                    break
                bound = there.get(bound[1], bound)
            if f"{bound[0]}.py::{bound[1]}" in self.sc.funcs:
                return f"{bound[0]}.py::{bound[1]}" == target.ident
            return bound[1] is not None and bound[1] in (target.bare, target.cls)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == "self" and target.cls:  # its own class, or one it is related to
                at: ws.Fn | None = unit
                while at is not None and not at.cls:
                    at = at.parent
                one, two = (x.rpartition(".")[2] for x in (at.cls if at else "", target.cls))
                return not self._apart(one, two)
            bound = self._bound(unit, node.value.id)
            if bound is not None:
                where = bound[0] if bound[1] is None else f"{bound[0]}/{bound[1]}"
                for file in (where, f"{where}/__init__"):
                    if f"{file}.py" in self.sc.trees:  # itself, or a module that passes it on
                        return file == module or name in self.sc.imports.get(f"{file}.py", {})
                if bound[1] is None:
                    return where == module
            if bound is not None and bound[0] == "?":
                return False
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute):
            if node.value.attr == module.rpartition("/")[2]:  # `domain.notes.save`
                return True
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Call):
            texts = [a.value for a in node.value.args if isinstance(a, ast.Constant)]
            if module.rpartition("/")[2] in texts:  # `getattr(domain, "notes").save`
                return True
        return bool(target.cls) or isinstance(node, ast.Call)

    # -- the callers of one function --------------------------------------------------------------

    def _apart(self, one: str, two: str) -> bool:
        """Two classes of ours: neither comes from the other, and no third one from both."""
        if one not in self.classes or one == two:
            return False

        def over(name: str, seen: set[str]) -> set[str]:
            for base in self.bases.get(name, set()) - seen:
                seen.add(base)
                over(base, seen)
            return seen

        return not any({one, two} <= {k} | over(k, set()) for k in self.classes)

    def callers(self, ident: str) -> set[str]:
        """Who can call it: every function that names it. A use that is not a plain call, a
        `Depends` or one of `known` is `lost`: red."""
        if ident in self._memo:
            return self._memo[ident]
        target = self.sc.funcs[ident]
        self._memo[ident] = set()  # a circle ends
        out: set[str] = set()
        marks = [x for root in target.nodes for x in getattr(root, "decorator_list", ())]
        said = {ast.unparse(x).rpartition(".")[2] for x in marks}
        reads = bool(said & {"property", "cached_property", "setter", "deleter"})
        if target.cls and target.bare.startswith("__"):  # run by the language: who has the class
            out |= self._naming(ident, target.cls.rpartition(".")[2])
        for mark in marks:
            func = mark.func if isinstance(mark, ast.Call) else mark
            if _label(func) not in PASSIVE:
                out |= self._known(ident, target, mark, f"decorated by {_label(func)}")
        for spelled in {target.bare} | self.aliases.get(target.bare, set()):
            for unit, node in self.names.get(spelled, ()):
                if self._names(unit, node, target, spelled):
                    out |= {unit.ident} if reads else self._used(unit, node, ident)
        if target.parent is not None:
            out.add(target.parent.ident)
            for root in target.nodes:
                if isinstance(root, ast.Lambda):
                    out |= self._used(target.parent, root, ident)
        self._memo[ident] = {k for k in out if not k.endswith("<module>") and k != ident}
        return self._memo[ident]

    def _naming(self, ident: str, label: str) -> set[str]:
        every = {label} | self.aliases.get(label, set())
        self.lost[ident].update(*(self.quoted.get(x, ()) for x in every))
        found = set()
        for unit, node in (named for x in every for named in self.names.get(x, ())):
            found.add(unit.ident)
            if self._kept(unit, node, ident.endswith(".__init__")):
                self.lost[ident].add(f"{unit.module}:{getattr(node, 'lineno', 0)} kept for later")
            call = self.parent.get(id(node))
            if isinstance(call, ast.Call) and _label(call.func) == "Depends":
                found |= self._depends(unit, call, ident)
            elif isinstance(call, ast.Call) and unit.ident.endswith("<module>"):
                self.lost[ident].add(f"{unit.module}:{call.lineno} an object made at import")
        return found.union(*(self.shown.get(x, set()) for x in every))

    def _kept(self, unit: ws.Fn, node: ast.AST, init: bool) -> bool:
        """Is this class, its object or this named dependency kept, where others can take it?"""
        place, made = node, False
        while (parent := self.parent.get(id(place))) is not None:
            if isinstance(parent, ast.Call) and place is parent.func:
                if made or init:  # it is used here, or `__init__` has run
                    return False
                made = True
            elif isinstance(parent, ast.Call):
                return _label(parent.func) not in ("Depends", "isinstance", "issubclass")
            elif isinstance(parent, ast.Assign | ast.AnnAssign | ast.NamedExpr | ast.TypeAlias):
                if place is getattr(parent, "annotation", None):
                    return False
                if unit.ident.endswith("<module>"):
                    return True
                shared = {
                    x
                    for root in unit.nodes
                    for n in ws.own(root)
                    if isinstance(n, ast.Global)
                    for x in n.names
                }
                return any(
                    not isinstance(to, ast.Name) or to.id in shared
                    for to in getattr(parent, "targets", None) or [getattr(parent, "target", None)]
                )
            elif isinstance(parent, ast.stmt | ast.arg | ast.arguments | ast.Attribute):
                return False
            place = parent
        return False

    def _known(self, ident: str, unit: ws.Fn, node: ast.AST, why: str) -> set[str]:
        place = f"{unit.module} {why}"
        for line in (place, why):
            if line in self.known and self.known[line][0] in ("", self._table(node)):
                self.used.add(line)
                return set(self.known[line][1]) & set(self.sc.funcs)
        self.lost[ident].add(f"{unit.module}:{getattr(node, 'lineno', 0)} {why}")
        return set()

    def _table(self, node: ast.AST | None) -> str:
        """The name of what this statement fills."""
        while node is not None and not isinstance(node, ast.stmt):
            node = self.parent.get(id(node))
        to = getattr(node, "targets", None) or [getattr(node, "target", None)]
        return _label(to[0]) if len(to) == 1 and to[0] is not None else ""

    def stale(self) -> list[str]:
        """The lines of `known` that do not fit any more. Ask it after the roads."""
        out = [f"{line}: not needed any more" for line in set(self.known) - self.used]
        for line, (table, readers, _) in self.known.items():
            module = line.partition(" ")[0]
            found = {
                unit.ident
                for name in {table} | self.aliases.get(table, set())
                for unit, node in self.names.get(name, ())
                if self._reads(unit, node, module)
            }
            for one in sorted(found ^ {x.removesuffix(" (names only)") for x in readers}):
                says = "reads" if one in found else "does not read"
                out.append(f"{line}: {one} {says} {table}")
        return sorted(out)

    def _reads(self, unit: ws.Fn, node: ast.AST, module: str) -> bool:
        """Is this name the one of that module? With a dot and no known module before it: yes."""
        if isinstance(node, ast.Name):
            bound = self._bound(unit, node.id)
            return unit.module == module if bound is None else f"{bound[0]}.py" == module
        before = node.value.id if isinstance(getattr(node, "value", None), ast.Name) else ""
        bound = self._bound(unit, before)
        return bound is None or f"{bound[0]}/{bound[1]}.py".replace("/None", "") == module

    def _used(self, unit: ws.Fn, node: ast.AST, ident: str) -> set[str]:
        """What happens to it at this place."""
        out, place = {unit.ident}, node
        while (parent := self.parent.get(id(place))) is not None:
            call = self.parent.get(id(parent)) if isinstance(parent, ast.keyword) else parent
            if isinstance(call, ast.Call):
                if place is call.func:
                    if unit.ident.endswith("<module>"):
                        self.at_start.add(ident)
                    return out
                bare = _label(call.func)
                if bare == "Depends":
                    return out | self._depends(unit, call, ident)
                if bare in RUNNERS:
                    return out
                return out | self._known(ident, unit, node, f"handed to {bare}")
            elif isinstance(parent, ast.arg | ast.Compare | ast.Expr | ast.If | ast.Raise):
                return out
            elif isinstance(
                parent,
                ast.stmt | ast.Attribute | ast.arguments | ast.comprehension | ast.NamedExpr,
            ):
                return out | self._known(ident, unit, node, f"used in {type(parent).__name__}")
            place = parent
        return out

    def _depends(self, unit: ws.Fn, node: ast.AST, ident: str) -> set[str]:
        """The function that has this `Depends(f)`, or who names what it is called:
        `NoteDep = Annotated[int, Depends(f)]`."""
        at: ast.AST | None = node
        while (at := self.parent.get(id(below := at))) is not None:
            if isinstance(at, NESTED):
                if below in (at.body if isinstance(at.body, list) else [at.body]):
                    break  # in its body: given to something else, such as `include_router`
                return {self.unit_of[id(at)].ident} if id(at) in self.unit_of else set()
            if isinstance(at, ast.Assign | ast.TypeAlias):
                made = at.targets[0] if isinstance(at, ast.Assign) else at.name
                if _label(at.value) != "APIRouter" and not isinstance(at.value, ast.Call):
                    return self._naming(ident, _label(made))
                break
        return self._known(ident, unit, node, "Depends in a place that is not a route")

    def started_elsewhere(self) -> list[str]:
        """A start of the server that somebody else calls too."""
        out = []
        for start, (word, only) in STARTED_BY.items():
            target = self.sc.funcs.get(start)
            for unit, node in self.names.get(target.bare, ()) if target else ():
                before = _label(node.value) if isinstance(node, ast.Attribute) else ""
                ours = word in before.lower() if word else unit.module == target.module
                ours = ours or (before == "self" and unit.module == target.module)
                if ours and unit.ident != only:
                    out.append(f"{start} is called by {unit.ident} too")
        return sorted(set(out))

    def up(self, writers: Iterable[str]) -> dict[str, str]:
        """Every function that can lead to one of the writers -> the next one on that road."""
        seen = dict.fromkeys(writers, "")
        todo = list(seen)
        while todo:
            at = todo.pop(0)  # breadth first: the shortest road is the one that is shown
            if at in STARTS:
                continue
            for caller in sorted(self.callers(at)):
                if caller not in seen:
                    seen[caller] = at
                    todo.append(caller)
        return seen


def _label(node: ast.AST) -> str:
    while isinstance(node, ast.Subscript):
        node = node.value
    return getattr(node, "id", None) or getattr(node, "attr", "")


def road(seen: dict[str, str], start: str) -> str:
    out = [start]
    while seen[out[-1]]:
        out.append(seen[out[-1]])
    return " -> ".join(out)
