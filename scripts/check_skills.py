#!/usr/bin/env python3
"""The skills guard (check.sh, CL-273): a skill's served text is the text that was reviewed.

    check_skills.py [repo-root]

For every `skills/<name>/`: `skill.json` must name the sha256 of the files it lists (the same value the server computes: sha256 over `path NUL length NUL
bytes`, files in path order) and the folder must hold a `REVIEWED` record whose `version`, `skill_md_sha256` and `served_sha256` are those of the text
now on disk. A text change therefore needs the same PR to bump the version, the manifest hash and the REVIEWED record (after the text was read again);
`reviewed_by` says who read it. Prints `skills/<name>: why`; exit 0 clean, 1 violations, 2 the tool failed. Standard library only.
"""

import hashlib
import json
import re
import sys
from pathlib import Path


def served_hash(files: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path, data in sorted(files.items()):
        digest.update(path.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    return digest.hexdigest()


def pins(text: str) -> dict[str, str]:
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"(?m)^([a-z_0-9]+):\s*(.*)$", text)}


def check(root: Path) -> list[str]:
    found: list[str] = []
    for folder in sorted(p for p in (root / "skills").iterdir() if p.is_dir()):
        name = f"skills/{folder.name}"
        try:
            manifest = json.loads((folder / "skill.json").read_text(encoding="utf-8"))
            files = {path: (folder / path).read_bytes() for path in manifest["files"]}
        except (OSError, ValueError, KeyError) as exc:
            found.append(f"{name}: skill.json or a listed file cannot be read ({type(exc).__name__})")
            continue
        served = served_hash(files)
        if manifest.get("sha256") != served:
            found.append(f"{name}: skill.json sha256 is not the hash of the files (now {served}): a text change bumps the version and the hash")
        reviewed = folder / "REVIEWED"
        if not reviewed.is_file():
            found.append(f"{name}: no REVIEWED record (version, skill_md_sha256, served_sha256, reviewed_by)")
            continue
        pinned = pins(reviewed.read_text(encoding="utf-8"))
        wanted = {
            "version": str(manifest.get("version")),
            "skill_md_sha256": hashlib.sha256(files.get("SKILL.md", b"")).hexdigest(),
            "served_sha256": served,
        }
        for key, value in wanted.items():
            if pinned.get(key) != value:
                found.append(f"{name}: REVIEWED {key} is {pinned.get(key)!r}, the text on disk gives {value!r}: read the text again, then update the record")
        if not pinned.get("reviewed_by"):
            found.append(f"{name}: REVIEWED has no reviewed_by")
    return found


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    try:
        violations = check(root)
    except OSError as exc:
        print(f"check_skills.py: {exc}", file=sys.stderr)
        return 2
    for line in violations:
        print(line)
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
