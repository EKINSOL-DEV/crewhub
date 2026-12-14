#!/usr/bin/env python3
"""CL-536: the release PUBLIC key lives in ONE source, `signing/minisign.pub`. Every other place that carries it must equal it exactly (prints one line per problem, exit 1):
  - `scripts/bootstrap.sh` (`PUBKEY="..." # BOOTSTRAP-KEY`: fetched alone, it cannot read the repository, so it stays a literal);
  - `docs/install.md`: every minisign public-key line in it, the `key id` lines (derived from the key: the 8 key-id bytes after the `Ed` tag, reversed, as minisign prints them) and the `key sha256` lines.
The tests read the file (they carry no literal). A key rotation changes the file, the bootstrap's PUBKEY and the docs lines, and nothing else. Standard library only, no network."""

import base64
import hashlib
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Same marker as services/api/tests/public_copy.py.
IS_PRIVATE_COPY = (ROOT / "scripts/lead/merge.sh").is_file()
KEY_RE = re.compile(r"RW[A-Za-z0-9+/]{54}")  # a minisign public key: 42 bytes, 56 base64 characters, starting `RW` (the `Ed` tag)
LOOSE_KEY_RE = re.compile(r"RW[A-Za-z0-9+/]{54}", re.I)  # the same shape in any letter case: a copy with a changed case is a different key, never a pass
ASSIGN_RE = re.compile(r"(?<![A-Za-z0-9_])PUBKEY\+?=")  # ANY assignment of PUBKEY, whatever stands before it (export, readonly, declare, local, `;`, `&&`)


def main() -> int:
    problems: list[str] = []
    source = (ROOT / "signing" / "minisign.pub").read_text().strip()
    if not KEY_RE.fullmatch(source):
        print("release key: signing/minisign.pub is not one minisign public-key line")
        return 1
    raw = base64.b64decode(source)
    if raw[:2] != b"Ed":
        print("release key: signing/minisign.pub is not an Ed25519 minisign key")
        return 1
    key_id = raw[2:10][::-1].hex().upper()
    sha = hashlib.sha256(source.encode()).hexdigest()

    bootstrap = ROOT / "scripts/bootstrap.sh"
    if IS_PRIVATE_COPY or bootstrap.exists():
        problems += bootstrap_problems(bootstrap.read_text().splitlines(), source)
    else:
        print("release key: skipped bootstrap verification because the public copy omits scripts/bootstrap.sh")
    docs = ROOT / "docs/install.md"
    if IS_PRIVATE_COPY or docs.exists():
        problems += docs_problems(docs.read_text(), source, key_id, sha)
    else:
        print("release key: skipped documentation check because the public copy omits docs/install.md")
    for line in problems:
        print(line)
    return 1 if problems else 0


def bootstrap_problems(boot_lines: list[str], source: str) -> list[str]:
    problems: list[str] = []
    code = [(n, line) for n, line in enumerate(boot_lines, 1) if not line.lstrip().startswith("#")]
    assigned = [(n, line) for n, line in code if ASSIGN_RE.search(line)]
    marked = [(n, m) for n, line in assigned if "# BOOTSTRAP-KEY" in line for m in [re.match(r'^PUBKEY="([^"]*)"\s*# BOOTSTRAP-KEY', line)] if m]
    if len(assigned) != 1 or len(marked) != 1:
        problems.append(f"release key: scripts/bootstrap.sh must assign PUBKEY exactly once, on the line PUBKEY=\"...\" # BOOTSTRAP-KEY (found {len(assigned)} assignment(s), {len(marked)} marked)")
    elif marked[0][1].group(1) != source:
        problems.append("release key: PUBKEY in scripts/bootstrap.sh does not equal signing/minisign.pub")
    for n, line in enumerate(boot_lines, 1):  # no other key literal anywhere in the script, comments included
        for k in LOOSE_KEY_RE.findall(line):
            if not (marked and n == marked[0][0] and k == source):
                problems.append(f"release key: scripts/bootstrap.sh line {n} carries a public-key literal outside the one PUBKEY line ({k[:12]}...)")

    verifying = 0
    for n, line in code:  # which key does the verification use? every `minisign ... -V ...` must pass exactly -P "$PUBKEY", nothing else
        if not re.search(r"(?<![A-Za-z0-9_])-V[A-Za-z]*(?![A-Za-z0-9_])", line):
            continue
        if not re.search(r"\bminisign\b", line):
            problems.append(f"release key: scripts/bootstrap.sh line {n} has a verify option (-V) outside a plain minisign call")
            continue
        verifying += 1
        try:
            words = shlex.split(line, comments=True, posix=True)
        except ValueError:
            problems.append(f"release key: scripts/bootstrap.sh line {n}: the minisign call cannot be read")
            continue
        keys = [words[i + 1] if i + 1 < len(words) else "" for i, w in enumerate(words) if w == "-P"]
        files = [w for w in words if w in ("-p", "-Vp", "-pV") or (w.startswith("-") and not w.startswith("--") and "p" in w[1:] and w != "-P")]
        if keys != ["$PUBKEY"] or files:
            problems.append(f'release key: scripts/bootstrap.sh line {n}: minisign verifies with {keys or files or "no key"}, not exactly -P "$PUBKEY"')
    if verifying == 0:
        problems.append("release key: scripts/bootstrap.sh has no minisign -V verification")

    return problems


def docs_problems(text: str, source: str, key_id: str, sha: str) -> list[str]:
    problems: list[str] = []
    found = LOOSE_KEY_RE.findall(text)
    if not found:
        problems.append("release key: docs/install.md shows no public key line")
    problems += [f"release key: docs/install.md carries a public key that is not signing/minisign.pub ({k[:12]}...)" for k in found if k != source]
    ids = re.findall(r"key id:\s*`?([0-9A-Fa-f]+)`?", text, re.I)  # every block, any letter case
    shas = re.findall(r"key sha256:\s*`?([0-9A-Fa-f]+)`?", text, re.I)
    if not ids or not shas:
        problems.append("release key: docs/install.md must show the key id and the key sha256")
    problems += [f"release key: the key id {i} in docs/install.md is not the id of signing/minisign.pub ({key_id})" for i in ids if i.upper() != key_id]
    problems += [f"release key: the key sha256 {s[:12]}... in docs/install.md is not that of signing/minisign.pub" for s in shas if s.lower() != sha]
    return problems


if __name__ == "__main__":
    sys.exit(main())
