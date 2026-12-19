"""CL-864: reading docs/plugin-api/ safely, for gen_plugin_docs.py and check_plugin_api_compat.py. Standard library only.

Every file of the folder is published, so it is read as its exact bytes and parsed STRICTLY:
- a duplicate key at any level is refused: a parser that keeps the last value would let the earlier one be published unchecked;
- NaN and Infinity are refused (not JSON);
- no symlink is followed: a file is opened with O_NOFOLLOW and must be a regular file, and `links` finds every symlink in the tree
  (the folder itself and its parents up to the repository root too) without following one.
A refusal is `Refused`, whose text is a fixed sentence and a fixed label given by the caller: never a text of the file.
"""

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any


class Refused(Exception):  # noqa: N818 (a refusal, not an error of the program)
    """A file that may not be read as published JSON. Its text is a fixed sentence (no text of the file)."""


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _value in pairs]
    if len(set(keys)) != len(keys):
        raise Refused("a duplicate key")
    return dict(pairs)


def _no_constant(_name: str) -> Any:
    raise Refused("NaN or Infinity")


def strict_loads(data: bytes, label: str) -> Any:
    """Parse bytes as strict JSON; `label` (a fixed name, never read from the file) goes into a refusal."""
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_no_constant)
    except Refused as exc:
        raise Refused(f"{label}: {exc}") from None
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Refused(f"{label}: not strict JSON") from None


def read_bytes(path: Path, label: str) -> bytes:
    """The bytes of a regular file, never through a symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise Refused(f"{label}: missing") from None
    except OSError:
        raise Refused(f"{label}: not readable as a regular file (a symlink is refused)") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused(f"{label}: not a regular file")
        chunks = []
        while chunk := os.read(fd, 1 << 16):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_json(path: Path, label: str) -> Any:
    return strict_loads(read_bytes(path, label), label)


def links(root: Path, top: Path) -> list[Path]:
    """Every symlink at or under `root`, and `root`'s parents up to `top`, without following any."""
    found = [p for p in (root, *root.parents) if p.is_relative_to(top) and p != top and p.is_symlink()]
    if found or not root.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        found += [Path(dirpath) / name for name in (*dirnames, *filenames) if (Path(dirpath) / name).is_symlink()]
    return sorted(found)
