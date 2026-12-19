"""CL-858 (S3): what plugin source may not name. A plugin runs in the server's process and can do
anything on purpose; the model protects against honest mistakes. The two shortcuts an honest
mistake can take are refused by name: an underscore attribute of the context (`ctx._anything`,
whatever the parameter of `register` is called) and the loader's own table (`loader_state`). The
review (and later the signature) keeps hostile code out; this is not a defence against it."""

import ast

TABLE_MODULE = "loader_state"


def internal_references(source: str) -> list[str]:
    """The refused references in a plugin's source, as short words; empty when there are none.
    A source that does not parse has none (the import reports it)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found: list[str] = []
    contexts = {"ctx"}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "register" and node.args.args:
            contexts.add(node.args.args[0].arg)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr.startswith("_")
            and not (node.attr.startswith("__") and node.attr.endswith("__"))
        ):
            if isinstance(node.value, ast.Name) and node.value.id in contexts:
                found.append(f"{node.value.id}.{node.attr}")
        elif isinstance(node, ast.Import):
            found += [a.name for a in node.names if TABLE_MODULE in a.name.split(".")]
        elif isinstance(node, ast.ImportFrom):
            names = [a.name for a in node.names]
            if TABLE_MODULE in (node.module or "").split(".") or TABLE_MODULE in names:
                found.append(f"import {node.module}")
    return found
