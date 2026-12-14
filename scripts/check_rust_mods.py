#!/usr/bin/env python3
"""Guard (CL-360): the desktop shell's Rust files, its `mod` lines and the text guards' inventory agree. Python only; no Rust toolchain is needed.

Three things, each a failure that names the file:
  1. every `.rs` file in apps/desktop/src-tauri/src except main.rs has a `mod <name>;` line in main.rs (a file with no line is never compiled);
  2. every `mod <name>;` line of main.rs has its file `<name>.rs` (a line with no file does not build);
  3. guards.rs's SOURCES (the files the text guards read, e.g. the spawn inventory) lists exactly the `.rs` files except guards.rs itself, and its declared length is the number of entries
     (a new file that is not listed is never scanned; a wrong length is a compile error).
Usage: check_rust_mods.py [SRC_DIR]   (default apps/desktop/src-tauri/src of this checkout). Exit 1 and one line per problem."""

import re
import sys
from pathlib import Path

MOD_LINE = re.compile(r"^\s*(?:pub(?:\([a-z]+\))?\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;", re.MULTILINE)
SOURCES_HEAD = re.compile(r"const SOURCES:\s*\[\(&str,\s*&str\);\s*(\d+)\]\s*=\s*\[(.*?)\n\];", re.DOTALL)
SOURCES_ENTRY = re.compile(r'\(\s*"([^"]+)"\s*,\s*include_str!\(\s*"([^"]+)"\s*\)\s*\)')


def problems(src: Path) -> list[str]:
    found: list[str] = []
    files = {p.name for p in src.glob("*.rs")}
    main = (src / "main.rs").read_text()
    declared = set(MOD_LINE.findall(main))
    for name in sorted(files - {"main.rs"}):
        if Path(name).stem not in declared:
            found.append(f"{name}: no `mod {Path(name).stem};` line in main.rs (the file is never compiled)")
    for name in sorted(declared):
        if f"{name}.rs" not in files:
            found.append(f"main.rs: `mod {name};` has no file {name}.rs")
    guards = src / "guards.rs"
    if not guards.is_file():
        return found
    head = SOURCES_HEAD.search(guards.read_text())
    if head is None:
        found.append("guards.rs: no `const SOURCES: [(&str, &str); N] = [...]` found")
        return found
    length, body = int(head.group(1)), head.group(2)
    entries = SOURCES_ENTRY.findall(body)
    listed = [name for name, _ in entries]
    for name, path in entries:
        if name != path:
            found.append(f"guards.rs: SOURCES entry {name} includes {path}")
    if length != len(entries):
        found.append(f"guards.rs: SOURCES is declared with length {length} but lists {len(entries)} files")
    for name in sorted(files - {"guards.rs"} - set(listed)):
        found.append(f"{name}: not in guards.rs SOURCES (the text guards never read it)")
    for name in sorted(set(listed) - files):
        found.append(f"guards.rs: SOURCES lists {name}, which is not a file")
    for name in sorted({n for n in listed if listed.count(n) > 1}):
        found.append(f"guards.rs: SOURCES lists {name} twice")
    if "guards.rs" in listed:
        found.append("guards.rs: SOURCES lists guards.rs itself (it holds the scanned texts as strings)")
    return found


def main(argv: list[str]) -> int:
    src = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1] / "apps" / "desktop" / "src-tauri" / "src"
    if not (src / "main.rs").is_file():
        print(f"{src}: no main.rs")
        return 1
    found = problems(src)
    print("\n".join(found))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
