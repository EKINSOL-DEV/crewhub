"""CL-610.7: the ONE "write or diff" step of every generator in scripts/ (gen_types_ts.py, gen_route_access.py, gen_design_mirror.py, gen_schemas.py).

A generator renders the text of its file and hands it to `emit`. Without `--check` the file is written. With `--check` nothing is written: the
rendered text is compared BYTE FOR BYTE with the committed file, and a stale file prints a short diff and the one command that fixes it, and counts as 1.
`check.sh` runs every generator with `--check` in one step. A new generated file costs one `emit` call and one name in that step.

Standard library only.
"""

import difflib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIFF_LINES = 60  # a short diff: enough to see what moved, never a whole generated file


def emit(target: Path, text: str | bytes, *, check: bool, fix: str, source: str = "generated", show_diff: bool = True) -> int:
    """Write `text` to `target`, or with `check` say whether the committed file is that text: 0 = current (or written), 1 = stale.
    The comparison and the write are on BYTES (a str is its UTF-8 bytes; no line end is ever translated): a CRLF file is not an LF file.
    The bytes are decoded only to print the diff. `fix` is the command (or the sentence) that makes it current; `source` names where the
    text comes from, in the diff's header. `show_diff=False` (CL-864: a public-docs generator) prints no line of either side, only that the
    file is stale: the committed side may hold text that was never reviewed for publication."""
    data = text.encode() if isinstance(text, str) else text
    if not check:
        target.write_bytes(data)
        return 0
    have = target.read_bytes() if target.exists() else b""
    if have == data:
        return 0
    name = str(target.relative_to(ROOT))
    if not show_diff:
        print(f"{name} is stale (no diff shown: run the command and read the change in git): {fix}")
        return 1
    old, new = (b.decode("utf-8", "replace").splitlines(True) for b in (have, data))
    diff = list(difflib.unified_diff(old, new, f"{name} (committed)", f"{name} ({source})", n=2))
    sys.stdout.writelines(line.replace("\r", "\\r") for line in diff[:DIFF_LINES])  # a carriage return is shown, not obeyed
    if diff and not diff[min(len(diff), DIFF_LINES) - 1].endswith("\n"):
        print()
    if len(diff) > DIFF_LINES:
        print(f"... {len(diff) - DIFF_LINES} more diff lines")
    if have.replace(b"\r\n", b"\n").replace(b"\r", b"\n") == data.replace(b"\r\n", b"\n").replace(b"\r", b"\n"):
        print("the two differ only in their line ends (CRLF or CR against LF)")
    print(f"\n{name} is stale: {fix}")
    return 1
