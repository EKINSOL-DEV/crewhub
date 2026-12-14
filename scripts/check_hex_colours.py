#!/usr/bin/env python3
"""The colours guard (check.sh): no hex colour literal outside tokens.css, comments excepted (CL-127). Standard library only.

    check_hex_colours.py <repo-root> <git-pathspec>...

Lists the tracked and untracked (not ignored) files the pathspecs select, blanks their comments, and reports every
`#` + 3-8 hex digits + word boundary left over, as `path:line: text`. Exit 0 clean, 1 violations, 2 the tool failed.

What a comment is, by file type:
  .css                 /* ... */ (several lines allowed); `//` is not a comment in CSS (url(http://x));
  .ts .tsx .js .jsx .mjs   /* ... */ and // to the end of the line, where `//` starts a comment only at the start of a line
                       or after `; { } , ( ) [ ] = + - * % & | ! ? ^ ~` (the last thing on the line before it): never after
                       text, `:` or `>`, so a URL in JSX text (`<a>https://x.y</a>`) does not hide what follows it;
  .html                <!-- ... --> and /* ... */ (the inline style and script blocks);
  anything else        no comments: every match counts.
A comment marker inside a string ('...', "...", `...`) is not a comment, and a hex colour inside a string is a
violation, like one in code or CSS. A '...' or "..." string ends at the line end, and a ' right after a letter (don't, in JSX text) opens none;
a template literal may span lines. Regex literals are not parsed: a `//` or a quote inside one is a known blind spot
(none in apps/web/src today). A PR number such as `#239` in a comment is therefore fine; `#239` in code still fails.
"""

import re
import subprocess
import sys
from pathlib import Path

HEX_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b")
SLASH_STAR = {".css", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".html"}
SLASH_SLASH = {".ts", ".tsx", ".js", ".jsx", ".mjs"}
COMMENT_AFTER = set(";{},()[]=+-*%&|!?^~")  # what may come before a `//` that starts a comment (or the line start)
STRINGS = {".css", ".ts", ".tsx", ".js", ".jsx", ".mjs"}  # html text has apostrophes everywhere: not tracked there


def blank_comments(text: str, suffix: str) -> str:
    """`text` with every comment replaced by spaces (newlines kept, so line numbers stay)."""
    block = suffix in SLASH_STAR
    line = suffix in SLASH_SLASH
    html = suffix == ".html"
    strings = suffix in STRINGS
    if not (block or html):
        return text
    out: list[str] = []
    last = ""  # the last non-space character written on the current line ("" = none yet)
    i, n = 0, len(text)

    def blank(chunk: str) -> str:
        return re.sub(r"[^\n]", " ", chunk)

    def emit(chunk: str) -> None:
        nonlocal last
        out.append(chunk)
        tail = chunk.rsplit("\n", 1)
        if len(tail) == 2:
            last = ""
        kept = tail[-1].rstrip()
        if kept:
            last = kept[-1]

    while i < n:
        c = text[i]
        two = text[i : i + 2]
        if html and text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            end = n if end < 0 else end + 3
            emit(blank(text[i:end]))
            i = end
        elif block and two == "/*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            emit(blank(text[i:end]))
            i = end
        elif line and two == "//" and (last == "" or last in COMMENT_AFTER):
            end = text.find("\n", i)
            end = n if end < 0 else end
            emit(blank(text[i:end]))
            i = end
        elif strings and c in "'\"`" and not (c == "'" and i > 0 and text[i - 1].isalnum()):  # don't: an apostrophe
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == c or (text[j] == "\n" and c != "`"):
                    break
                j += 1
            end = min(j + 1, n) if j < n and text[j] == c else min(j, n)
            emit(text[i:end])
            i = end
        else:
            emit(c)
            i += 1
    return "".join(out)


def violations(path: str, text: str) -> list[tuple[int, str]]:
    stripped = blank_comments(text, Path(path).suffix)
    lines = text.splitlines()
    return [(no, lines[no - 1].strip()) for no, ln in enumerate(stripped.splitlines(), 1) if HEX_RE.search(ln)]


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    root = Path(sys.argv[1])
    ls = subprocess.run(  # noqa: S603
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *sys.argv[2:]],  # noqa: S607
        cwd=root, capture_output=True, check=False,
    )
    if ls.returncode != 0:
        print(f"git ls-files failed: {ls.stderr.decode(errors='replace').strip()}")
        return 2
    found = 0
    for rel in sorted({f for f in ls.stdout.decode().split("\0") if f}):
        p = root / rel
        if not p.is_file():
            continue  # deleted in the working tree
        for no, text in violations(rel, p.read_text(errors="replace")):
            print(f"{rel}:{no}: {text}")
            found += 1
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
