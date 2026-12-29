"""An in-memory filesystem for the service's power-cut tests (CL-536 slice 5). It implements the `service_fs.RealFs` interface and keeps what was WRITTEN apart from what
is DURABLE: a file's content survives a power cut only after `fsync_file`, a directory entry (a create, a rename, an unlink, a symlink) only after `fsync_dir` of the
directory it is in. `crash()` throws away everything that is not durable, exactly as a power cut does. A symbolic link on a path is refused like RealFs refuses it."""

from __future__ import annotations

import hashlib
import io
import itertools
import json
import os
from collections.abc import Callable
from pathlib import Path

import service_fs

_INODES = itertools.count(1000)


class Node:
    def __init__(self, kind: str, target: str = "") -> None:
        self.kind = kind  # "file", "dir" or "link"
        self.inode = next(_INODES)  # CL-548: what the uninstall plan recognises an entry by
        self.uid = os.getuid()
        self.mode = 0o700 if kind == "dir" else 0o600
        self.nlink = 1  # hard links to this node (a test sets it; `remove_if` and `take_lock` refuse more than one)
        self.dev = 7
        self.target = target
        self.live = b""
        self.durable = b""
        self.entries: dict[str, Node] = {}
        self.durable_entries: dict[str, Node] = {}


class FakeFs:
    def __init__(self) -> None:
        self.root = Node("dir")
        self.fsyncs: list[tuple[str, str]] = []
        self.held: set[str] = set()  # paths whose lock another process holds (CL-548)
        self.locks: set[int] = (
            set()
        )  # the inodes whose lock is held RIGHT NOW (by another process or by `take_lock`): one registered lock per inode
        self.hooks: dict[
            str, Callable[[], None]
        ] = {}  # path -> something that happens right before `remove_if` looks at that path (a racing process)
        self.removes_with_lock: list[
            bool
        ] = []  # for each `remove_if`: was our lock held at that moment?
        self.lock_inodes_taken: set[int] = set()  # the inodes `take_lock` took
        self.removed: list[str] = []  # every path `remove_if` deleted, in order

    # ---- walking
    def _walk(
        self, path: Path, *, parent: bool = False, create_missing: bool = False
    ) -> tuple[Node, str] | Node | None:
        parts = path.parts[1:]
        node = self.root
        stop = len(parts) - 1 if parent else len(parts)
        for part in parts[:stop]:
            child = node.entries.get(part)
            if child is None:
                return None
            if child.kind == "link":
                raise service_fs.UnsafePath(f"{part} is a link")
            node = child
            if node.kind != "dir":
                return None
        return (node, parts[-1]) if parent else node

    def _node(self, path: Path) -> Node | None:
        parent = self._walk(path, parent=True)
        if parent is None:
            return None
        directory, name = parent
        return directory.entries.get(name)

    def _dirnode(self, path: Path) -> Node:
        node = self._walk(path)
        if node is None or node.kind != "dir":
            raise FileNotFoundError(str(path))
        return node

    # ---- reading
    def exists(self, path: Path) -> bool:
        return self._node(path) is not None  # a link on the way raises UnsafePath, as RealFs does

    def is_dir(self, path: Path) -> bool:
        node = self._node(path)
        return node is not None and node.kind == "dir"

    def open_read(self, path: Path) -> io.BytesIO:
        node = self._node(path)
        if node is None:
            raise FileNotFoundError(str(path))
        if node.kind != "file":
            raise service_fs.UnsafePath(f"{path.name} is not a plain file")
        return io.BytesIO(node.live)

    def read_bytes(self, path: Path, max_bytes: int = 1 << 24) -> bytes:
        with self.open_read(path) as handle:
            return handle.read(max_bytes + 1)

    def listdir(self, path: Path) -> list[str]:
        return sorted(self._dirnode(path).entries)

    def readlink(self, path: Path) -> str | None:
        node = self._node(path)
        return node.target if node is not None and node.kind == "link" else None

    def sha256(self, path: Path) -> str:
        return hashlib.sha256(self.read_bytes(path, 1 << 40)).hexdigest()

    # ---- writing (NOT durable)
    def create(self, path: Path, mode: int = 0o600) -> io.BytesIO:
        directory, name = self._walk(path, parent=True) or (None, "")  # type: ignore[misc]
        if directory is None or directory.kind != "dir":
            raise FileNotFoundError(str(path.parent))
        if name in directory.entries:
            raise FileExistsError(str(path))
        node = Node("file")
        directory.entries[name] = node

        class Writer(io.BytesIO):
            def close(self) -> None:
                node.live = self.getvalue()
                super().close()

            def flush(self) -> None:
                node.live = self.getvalue()
                super().flush()

        return Writer()

    def write_new(self, path: Path, data: bytes, mode: int = 0o600) -> None:
        with self.create(path, mode) as handle:
            handle.write(data)

    def append(self, path: Path, data: bytes, mode: int = 0o600) -> None:
        node = self._node(path)
        if node is None:
            self.write_new(path, data, mode)
        else:
            node.live += data

    def mkdir(self, path: Path, mode: int = 0o700) -> None:
        directory, name = self._walk(path, parent=True) or (None, "")  # type: ignore[misc]
        if directory is None or directory.kind != "dir":
            raise FileNotFoundError(str(path.parent))
        if name in directory.entries:
            raise FileExistsError(str(path))
        directory.entries[name] = Node("dir")

    def rename(self, src: Path, dst: Path, *, overwrite: bool = False) -> None:
        sdir, sname = self._walk(src, parent=True) or (None, "")  # type: ignore[misc]
        ddir, dname = self._walk(dst, parent=True) or (None, "")  # type: ignore[misc]
        if sdir is None or ddir is None or sname not in sdir.entries:
            raise FileNotFoundError(str(src))
        if not overwrite and (dname in ddir.entries):
            raise FileExistsError(str(dst))
        if not overwrite and sdir.entries[sname].kind == "link":
            raise service_fs.UnsafePath(f"{sname} is a link")
        ddir.entries[dname] = sdir.entries.pop(sname)

    def link_new(self, src: Path, dst: Path) -> None:
        """A hard link (the same node under a second name); an existing `dst` is refused, as `os.link` refuses it."""
        sdir, sname = self._walk(src, parent=True) or (None, "")  # type: ignore[misc]
        ddir, dname = self._walk(dst, parent=True) or (None, "")  # type: ignore[misc]
        if sdir is None or ddir is None or sname not in sdir.entries:
            raise FileNotFoundError(str(src))
        if dname in ddir.entries:
            raise FileExistsError(str(dst))
        node = sdir.entries[sname]
        node.nlink += 1
        ddir.entries[dname] = node

    def unlink(self, path: Path) -> None:
        directory, name = self._walk(path, parent=True) or (None, "")  # type: ignore[misc]
        if directory is None or name not in directory.entries:
            raise FileNotFoundError(str(path))
        if directory.entries[name].nlink > 1:  # the other name of a hard link keeps the node
            directory.entries[name].nlink -= 1
        del directory.entries[name]

    def rmdir(self, path: Path) -> None:
        self.unlink(path)

    def rmtree(self, path: Path) -> None:
        self.unlink(path)
        self.fsync_dir(path.parent)

    def symlink(self, path: Path, target: str) -> None:
        directory, name = self._walk(path, parent=True) or (None, "")  # type: ignore[misc]
        if directory is None:
            raise FileNotFoundError(str(path.parent))
        if name in directory.entries:
            raise FileExistsError(str(path))
        directory.entries[name] = Node("link", target)

    def copy(self, src: Path, dst: Path, mode: int = 0o600) -> str:
        data = self.read_bytes(src, 1 << 40)
        self.write_new(dst, data, mode)
        return hashlib.sha256(data).hexdigest()

    # ---- durability
    def fsync_file(self, path: Path) -> None:
        node = self._node(path)
        if node is None or node.kind != "file":
            raise FileNotFoundError(str(path))
        node.durable = node.live
        self.fsyncs.append(("file", str(path)))

    def fsync_dir(self, path: Path) -> None:
        node = self._dirnode(path)
        node.durable_entries = dict(node.entries)
        self.fsyncs.append(("dir", str(path)))

    def db_write(self, path: Path, data: bytes) -> None:
        """A database engine's write: it syncs the file itself (and the file already exists)."""
        node = self._node(path)
        if node is None:
            raise FileNotFoundError(str(path))
        node.live = node.durable = data

    def sync_all(self) -> None:
        """Make everything that exists durable (the world a test starts from)."""

        def walk(node: Node) -> None:
            node.durable = node.live
            node.durable_entries = dict(node.entries)
            for child in node.entries.values():
                walk(child)

        walk(self.root)

    def crash(self, persist: tuple[Path, ...] = ()) -> None:
        """A power cut: everything not durable is lost. `persist` lists directories whose pending entries the disk happened to write anyway."""
        for directory in persist:
            self.fsync_dir(directory)

        def restore(node: Node) -> None:
            node.live = node.durable
            node.entries = dict(node.durable_entries)
            for child in node.entries.values():
                restore(child)

        restore(self.root)

    # ---- CL-548: the uninstall's reads, checked delete and lock (the same contract as RealFs: a link on the way raises UnsafePath)
    def lstat(self, path: Path) -> service_fs.Stat | None:
        node = self._node(path)
        if node is None:
            return None
        kind = node.kind
        return service_fs.Stat(
            kind, node.inode, len(node.live), node.mode, node.uid, node.nlink, node.dev
        )

    def names(self, path: Path) -> list[str]:
        return self.listdir(path)

    def digest(self, path: Path) -> str | None:
        node = self._node(path)
        return (
            hashlib.sha256(node.live).hexdigest()
            if node is not None and node.kind == "file"
            else None
        )

    def target(self, path: Path) -> str | None:
        return self.readlink(path)

    def peek(self, path: Path, max_bytes: int = 1 << 20) -> bytes | None:
        node = self._node(path)
        return node.live[:max_bytes] if node is not None and node.kind == "file" else None

    def read_private(self, path: Path, uid: int, max_bytes: int = 1 << 24) -> bytes | None:
        node = self._node(path)
        if node is None:
            return None
        if node.kind != "file" or node.uid != uid or node.mode & 0o177:
            raise service_fs.UnsafePath(f"{path.name} is not a private plain file of this user")
        return node.live[:max_bytes]

    def remove_if(
        self,
        path: Path,
        want: service_fs.Stat,
        digest: str | None = None,
        target: str | None = None,
        single: bool = True,
    ) -> str:
        hook = self.hooks.pop(str(path), None)
        if hook is not None:
            hook()
        parent = self._walk(path, parent=True)
        if parent is None:
            return "missing"
        directory, name = parent
        node = directory.entries.get(name)
        if node is None:
            return "missing"
        self.removes_with_lock.append(bool(self.lock_inodes_taken & self.locks))
        if node.kind != want.kind or node.inode != want.inode or node.dev != want.dev:
            return "changed"
        if single and node.kind != "dir" and node.nlink != 1:
            return "changed"
        if (
            want.kind == "file"
            and digest is not None
            and hashlib.sha256(node.live).hexdigest() != digest
        ):
            return "changed"
        if want.kind == "link" and node.target != target:
            return "changed"
        if want.kind == "dir" and node.entries:
            return "not empty"
        if node.nlink > 1:  # the other name of a hard link keeps the node
            node.nlink -= 1
        del directory.entries[name]
        self.removed.append(str(path))
        return "deleted"

    def take_lock(
        self, path: Path, uid: int, expect: tuple[int, int] | None = None
    ) -> service_fs.HeldLock:
        node = self._node(path)
        if node is None:
            raise service_fs.LockRefused(
                "the owner lock file is missing, so it cannot be proved that nothing runs"
            )
        if node.kind != "file" or node.nlink != 1:
            raise service_fs.LockRefused(
                "the owner lock file is not a plain file of this user with one link"
            )
        if expect is None or (node.dev, node.inode) != expect:
            raise service_fs.LockRefused(
                "the owner lock file is not the one the plan recorded (it was replaced since)"
            )
        if str(path) in self.held or node.inode in self.locks:
            raise service_fs.LockRefused(
                "something still holds the owner lock of the database (a server is running)"
            )
        self.locks.add(node.inode)
        self.lock_inodes_taken.add(node.inode)
        fs, inode = self, node.inode

        class Held(service_fs.HeldLock):
            def close(self) -> None:
                fs.locks.discard(inode)

        return Held(-1, node.inode)

    def lock_folder(self, path: Path, *, shared: bool = False) -> service_fs.HeldLock:
        node = self._node(path)
        if node is None:
            raise FileNotFoundError(str(path))
        if node.inode in self.locks:
            raise service_fs.LockRefused("another process holds this folder")
        self.locks.add(node.inode)
        fs = self

        class Held(service_fs.HeldLock):
            def close(self) -> None:
                fs.locks.discard(self.inode)

        return Held(node.inode, node.inode)

    # ---- test helpers
    def tree_files(self, path: Path) -> dict[str, bytes]:
        out: dict[str, bytes] = {}

        def walk(node: Node, prefix: str) -> None:
            for name, child in node.entries.items():
                if child.kind == "dir":
                    walk(child, f"{prefix}{name}/")
                elif child.kind == "file":
                    out[f"{prefix}{name}"] = child.live

        walk(self._dirnode(path), "")
        return out

    def put(self, path: Path, data: bytes | str) -> None:
        """Test setup: make the directories and the file (live only; call sync_all afterwards)."""
        node = self.root
        for part in path.parts[1:-1]:
            node = node.entries.setdefault(part, Node("dir"))
        leaf = Node("file")
        leaf.live = data.encode() if isinstance(data, str) else data
        node.entries[path.name] = leaf

    def link(self, path: Path, target: str) -> None:
        node = self.root
        for part in path.parts[1:-1]:
            node = node.entries.setdefault(part, Node("dir"))
        node.entries[path.name] = Node("link", target)

    def mkdirs(self, path: Path) -> None:
        node = self.root
        for part in path.parts[1:]:
            node = node.entries.setdefault(part, Node("dir"))


class FakeDb:
    """The database seam over FakeFs files: a database is the JSON `{"v": schema, "rows": [...], "audit": [iso, ...]}`."""

    def __init__(self, fs: FakeFs) -> None:
        self.fs = fs

    def _load(self, path: Path) -> dict | None:
        try:
            return json.loads(self.fs.read_bytes(path, 1 << 30))
        except (OSError, ValueError, service_fs.UnsafePath):
            return None

    def schema(self, path: Path) -> int | None:
        data = self._load(path)
        return None if data is None else int(data["v"])

    def integrity_ok(self, path: Path) -> bool:
        data = self._load(path)
        return data is not None and data.get("ok", True) is True

    def known_schema(self, release: Path) -> int:
        folder = release / "services" / "api" / "src" / "crewhub_loops" / "db" / "migrations"
        return len([n for n in self.fs.listdir(folder) if n[:3].isdigit()])

    def audit_since(self, path: Path, iso: str) -> int:
        data = self._load(path) or {}
        return len([a for a in data.get("audit", []) if a > iso])

    def known_files(self, path: Path) -> set[str]:
        data = self._load(path)
        if data is None:
            raise ValueError("this database cannot be read")
        return set(data.get("files", []))
