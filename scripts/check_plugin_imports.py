#!/usr/bin/env python3
"""The plugin import guard (check.sh, CL-261): a plugin's web part imports only its own folder and `@crewhub/plugin-sdk`, and the plugin folders hold no symlink.

    check_plugin_imports.py <repo-root>

Scans every file under `plugins/<id>/web/` (.ts .tsx .js .jsx .mjs .css) and reports, as `path:line: why`:
  - an import, re-export, dynamic `import("...")`, `require("...")` or CSS `@import` / `url(...)` whose target is a bare package other than
    `@crewhub/plugin-sdk` (react, another library, another plugin), an absolute path or a URL;
  - a relative target that resolves outside `plugins/<id>/` (for example into `apps/web/src`);
  - a computed `import(expr)` / `require(expr)` (a target nobody can read here);
  - any symbolic link anywhere under `plugins/` (a link could point out of the folder and the build would follow it).
Comments are blanked first (/* */ and whole-line //), so a sentence that mentions an import is not one. Exit 0 clean, 1 violations, 2 the tool failed.
Standard library only.
"""

import os
import re
import sys
from pathlib import Path

from files_in import files_in

SDK = "@crewhub/plugin-sdk"
EXTENSIONS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".css"}
BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
LINE_COMMENT = re.compile(r"^\s*//.*$", re.MULTILINE)
# `import x from "t"`, `import "t"`, `export * from "t"`, `export { a } from "t"`, `@import "t"`, `@import url("t")`, `url("t")`
STATIC = re.compile(r"""(?:\bfrom\s*|\bimport\s*|@import\s*(?:url\(\s*)?|\burl\(\s*)(["'])(?P<target>[^"']*)\1""")
DYNAMIC = re.compile(r"""\b(?:import|require)\s*\(\s*(?P<arg>["'][^"']*["']|[^)]*)\)""")


def blank(text: str) -> str:
    """Comments replaced by the same number of newlines, so a line number stays right."""
    keep_lines = lambda m: "\n" * m.group(0).count("\n")  # noqa: E731
    return LINE_COMMENT.sub("", BLOCK_COMMENT.sub(keep_lines, text))


def why(plugin_dir: Path, file: Path, target: str) -> str | None:
    if target == SDK or target.startswith(SDK + "/"):
        return None
    if target.startswith("."):
        resolved = Path(os.path.normpath(file.parent / target))
        inside = resolved == plugin_dir or plugin_dir in resolved.parents
        return None if inside else f'"{target}" leaves the plugin folder'
    return f'"{target}" is not the plugin SDK or a file of the plugin'


def scan(root: Path) -> list[str]:
    found: list[str] = []
    plugins = root / "plugins"
    files_in(plugins, "*/**/*")  # refuses a folder without a plugin
    for current, folders, files in os.walk(plugins):
        folders[:] = [d for d in folders if d != "__pycache__"]
        for name in [*folders, *files]:
            path = Path(current) / name
            if path.is_symlink():
                found.append(f"{path.relative_to(root)}: a symbolic link in a plugin folder")
    for plugin_dir in sorted(p for p in plugins.iterdir() if p.is_dir() and not p.is_symlink()):
        web = plugin_dir / "web"
        if not web.is_dir() or web.is_symlink():
            continue
        for current, _folders, files in os.walk(web):
            for name in sorted(files):
                file = Path(current) / name
                if file.suffix not in EXTENSIONS or file.is_symlink():
                    continue
                text = blank(file.read_text(encoding="utf-8", errors="replace"))
                for number, line in enumerate(text.splitlines(), 1):
                    for match in STATIC.finditer(line):
                        problem = why(plugin_dir, file, match.group("target"))
                        if problem:
                            found.append(f"{file.relative_to(root)}:{number}: {problem}")
                    for match in DYNAMIC.finditer(line):
                        arg = match.group("arg").strip()
                        if arg[:1] in "\"'":
                            problem = why(plugin_dir, file, arg[1:-1])
                            if problem:
                                found.append(f"{file.relative_to(root)}:{number}: {problem}")
                        else:
                            found.append(f"{file.relative_to(root)}:{number}: a computed import cannot be checked")
    return found


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        violations = scan(Path(sys.argv[1]).resolve())
    except OSError as exc:
        print(f"check_plugin_imports.py: {exc}", file=sys.stderr)
        return 2
    for line in violations:
        print(line)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
