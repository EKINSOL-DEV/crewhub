"""CL-656 (PR 1): a release's identity is described once. The inventory's hashes (`service_release.tree_hash`, `venv_hash`) and the uninstall's
(`service_remove.release_digests`) are the same hex for one tree, and that hex is the one the code gave BEFORE the rows were shared (a changed hash would make
every uninstall leave every release in place). The tree is made in a temp folder by the test; no key, no install."""

import os
import stat
from pathlib import Path

import service_fs
import service_release
import service_remove

TREE = "4852467ad3f77ffaef039aecb2581818dd5ba0fb88391ef4ce68611fbf7504ce"
VENV = "5e63c2e8a019189ddd95987e162cb0f5d48f09274e84b5a6745a9b5b1f8c122a"


def make_release(root: Path) -> Path:
    rel = root / "v1"
    (rel / "services/api").mkdir(parents=True)
    (rel / "a.txt").write_bytes(b"alpha\n")
    (rel / "bin").mkdir()
    (rel / "bin/run").write_bytes(b"#!/bin/sh\n")
    os.chmod(rel / "bin/run", 0o755)
    (rel / "services/api/uv.lock").write_bytes(b"lock\n")
    (rel / "z dir").mkdir()
    (rel / "z dir/bé.txt").write_bytes(b"beta")
    (rel / ".venv/bin").mkdir(parents=True)
    (rel / ".venv/bin/python").write_bytes(b"py")
    os.chmod(rel / ".venv/bin/python", 0o755)
    (rel / ".venv/lib.txt").write_bytes(b"lib")
    os.symlink("bin/python", rel / ".venv/python3")
    (rel / ".venv/sub").mkdir()
    (rel / ".venv/sub/x").write_bytes(b"x")
    (rel / ".venv-ok").write_bytes(b"skipped")
    (rel / ".tree-sha256").write_bytes(b"skipped")
    return rel


def nodes_of(rel: Path) -> list[service_remove.Node]:
    nodes = []
    for here, dirs, files in os.walk(rel, followlinks=False):
        for name in dirs + files:
            path = Path(here) / name
            info = os.lstat(path)
            st = service_fs.Stat(
                "other", info.st_ino, info.st_size, info.st_mode, info.st_uid, info.st_nlink
            )
            rel_name = path.relative_to(rel).as_posix()
            if stat.S_ISLNK(info.st_mode):
                nodes.append(service_remove.Node(rel_name, "link", st, target=os.readlink(path)))
            elif stat.S_ISREG(info.st_mode):
                nodes.append(
                    service_remove.Node(
                        rel_name, "file", st, digest=service_release.sha256_file(path)
                    )
                )
            else:
                nodes.append(service_remove.Node(rel_name, "dir", st))
    return nodes


def test_the_inventory_hashes_and_the_uninstall_hashes_are_the_same_hex_as_before(
    tmp_path: Path,
) -> None:
    rel = make_release(tmp_path)
    tree, venv = service_release.tree_hash(rel), service_release.venv_hash(rel / ".venv")
    assert service_remove.release_digests(nodes_of(rel)) == (tree, venv)
    assert (tree, venv) == (TREE, VENV)
