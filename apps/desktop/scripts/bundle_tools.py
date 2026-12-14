#!/usr/bin/env python3
"""The small, testable pieces of the app-bundle scripts (CL-297 S10a): build-app.sh, seal-app.sh and the Mac proof m10b call this file.

Python 3.9 on purpose (the macOS system python3): no `match`, no `X | Y` at runtime, no tomllib. Nothing here writes, except `search`'s temp file for a PyInstaller
archive (a temp folder of its own, removed).

  digest <folder>                        one sha256 over the sha256 + mode of every file and the target of every symlink (directory modes are left out);
                                         prints "<64 hex> <entries>": callers print only the first 12 characters, a longer hex string is refused by chat DMs
  macho <app>                            the Mach-O files of a bundle, in signing order (inside-out: deepest first; Contents/MacOS last)
  search <root> <needle>...              a byte search over EVERY file of a tree (see below); exit 1 = found, 3 = not fully searched, 0 = searched, none
  plist <Info.plist> <key>               one key of an Info.plist
  names <folder>                         the sorted entry names of a folder, one per line
"""

from __future__ import annotations

import hashlib
import os
import plistlib
import struct
import sys
import tempfile
import zipfile

CHUNK = 1 << 20
MACHO_MAGICS = {
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
}
FAT_MAGICS = {b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"}
CARCHIVE_COOKIE = b"MEI\x0c\x0b\x0a\x0b\x0e"


def _files(root: str):
    """Every regular file and every symlink under root, as (relative path, absolute path, is_link); links are never followed."""
    for here, dirs, names in os.walk(root, followlinks=False):
        dirs.sort()
        for name in sorted(names):
            path = os.path.join(here, name)
            yield os.path.relpath(path, root), path, os.path.islink(path)
        for name in list(dirs):  # a symlink to a folder is listed by os.walk among the dirs and not entered
            path = os.path.join(here, name)
            if os.path.islink(path):
                dirs.remove(name)
                yield os.path.relpath(path, root), path, True


def digest(root: str) -> tuple[str, int]:
    lines = []
    for rel, path, is_link in _files(root):
        if is_link:
            lines.append("L %s %s" % (rel, os.readlink(path)))
            continue
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                h.update(chunk)
        lines.append("F %s %o %s" % (h.hexdigest(), os.stat(path).st_mode & 0o7777, rel))
    lines.sort()
    return hashlib.sha256("\n".join(lines).encode()).hexdigest(), len(lines)


PYZ_ITEM_NSPKG = 3  # PyInstaller's PEP-420 namespace package typecode (loader/pyimod01_archive.py); checked against the installed PyInstaller when it is used


def pyz_entry_is_empty(entry) -> bool:
    """True only for a PYZ table-of-contents entry (typecode, offset, length) that is a namespace package with NO data (length 0)."""
    if not isinstance(entry, tuple) or len(entry) != 3:
        return False
    typecode, _offset, length = entry
    nspkg = PYZ_ITEM_NSPKG
    try:
        from PyInstaller.loader.pyimod01_archive import PYZ_ITEM_NSPKG as installed  # type: ignore[import-not-found]
        nspkg = installed
    except Exception:  # noqa: BLE001
        pass
    return typecode == nspkg and length == 0


def _is_macho(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(8)
    except OSError:
        return False
    magic = head[:4]
    if magic in MACHO_MAGICS:
        return True
    if magic in FAT_MAGICS and len(head) == 8:  # 0xcafebabe is also a Java class: a fat header counts few architectures
        count = struct.unpack(">I", head[4:8])[0]
        return 1 <= count <= 8
    return False


def macho(app: str) -> list[str]:
    """Mach-O regular files of the bundle, deepest first, those in Contents/MacOS after all the others (sorted by path inside each group)."""
    outside, inside = [], []
    prefix = os.path.join("Contents", "MacOS") + os.sep
    for rel, path, is_link in _files(app):
        if is_link or not _is_macho(path):
            continue
        (inside if rel.startswith(prefix) else outside).append(rel)
    outside.sort(key=lambda r: (-r.count(os.sep), r))
    inside.sort()
    return outside + inside


class Searcher:
    """A needle may be anywhere: in a plain file, in a member of a zip (base_library.zip, wheels, an .app archive), or in the compressed Python code and
    data of a PyInstaller archive (the frozen sidecar's code is zlib-compressed INSIDE its executable, so a plain byte search never sees it: proved with a
    made-up PyInstaller folder in prove-bundle-tools.py). The PyInstaller readers come from the PyInstaller that is importable (the sidecar build's venv python);
    when a PyInstaller archive is found and they cannot be used, the search says so (exit 3) instead of saying 'none found'."""

    def __init__(self, needles: list[str]):
        self.needles = [n.encode() for n in needles]
        self.wide = [n.decode().encode("utf-16-le") for n in self.needles]
        self.labels = {n.encode(): n for n in needles}
        self.found: list[str] = []
        self.files = self.zip_members = self.archives = self.archive_entries = self.empty_entries = 0
        self.unsearched: list[str] = []
        self.overlap = max([len(w) for w in self.wide] + [len(CARCHIVE_COOKIE)]) + 1
        self.cookie = False

    def _hit(self, data: bytes) -> list[str]:
        return [self.labels[n] for n, w in zip(self.needles, self.wide) if n in data or w in data]

    def _stream(self, f, where: str) -> None:
        tail = b""
        seen = set()
        for chunk in iter(lambda: f.read(CHUNK), b""):
            window = tail + chunk
            if CARCHIVE_COOKIE in window:
                self.cookie = True
            for label in self._hit(window):
                if label not in seen:
                    seen.add(label)
                    self.found.append("%s in %s" % (label, where))
            tail = window[-self.overlap :]

    def _data(self, data: bytes, where: str) -> None:
        for label in self._hit(data):
            self.found.append("%s in %s" % (label, where))

    def _names(self, text: str, where: str) -> None:
        for label in self._hit(text.encode()):
            self.found.append("%s in the NAME %s" % (label, where))

    def _zip(self, path: str, where: str) -> None:
        try:
            with zipfile.ZipFile(path) as z:
                for info in z.infolist():
                    self.zip_members += 1
                    self._names(info.filename, where)
                    if info.is_dir():
                        continue
                    with z.open(info) as member:
                        self._stream(member, "%s (zip member %s)" % (where, info.filename))
        except (zipfile.BadZipFile, OSError, NotImplementedError, RuntimeError) as exc:
            self.unsearched.append("%s (zip: %s)" % (where, exc))

    def _carchive(self, path: str, where: str) -> None:
        try:
            from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            self.unsearched.append("%s (a PyInstaller archive, and PyInstaller cannot be imported here: %s)" % (where, type(exc).__name__))
            return
        try:
            reader = CArchiveReader(path)
            self.archives += 1
            for name, entry in list(reader.toc.items()):
                typecode = entry[4]
                data = reader.extract(name)
                self.archive_entries += 1
                self._names(name, where)
                if isinstance(data, (bytes, bytearray)):
                    self._data(bytes(data), "%s (archive entry %s)" % (where, name))
                if typecode in ("z", "Z") and isinstance(data, (bytes, bytearray)):
                    with tempfile.TemporaryDirectory() as tmp:
                        pyz = os.path.join(tmp, "pyz")
                        with open(pyz, "wb") as out:
                            out.write(bytes(data))
                        inner = ZlibArchiveReader(pyz, 0)
                        for module in list(inner.toc):
                            raw = inner.extract(module, raw=True)
                            self.archive_entries += 1
                            if not isinstance(raw, (bytes, bytearray)):
                                # READ in PyInstaller (loader/pyimod01_archive.py ZlibArchiveReader.extract, and archive/writers.py): extract() returns None for exactly
                                # ONE kind of entry, typecode PYZ_ITEM_NSPKG, "PEP-420 namespace package does not have a data blob"; the writer records it with
                                # length 0. So it is "nothing to search" ONLY when the table of contents says that kind AND length 0, per entry. Any other None
                                # stays NOT SEARCHED.
                                if pyz_entry_is_empty(inner.toc.get(module)):
                                    self.empty_entries += 1
                                    self._names(module, where)
                                else:
                                    self.unsearched.append("%s (module %s in %s gave no bytes and is not an empty namespace package: toc %r)" % (where, module, name, inner.toc.get(module)))
                                continue
                            self._data(bytes(raw), "%s (frozen module %s)" % (where, module))
                            self._names(module, where)
        except Exception as exc:  # noqa: BLE001
            self.unsearched.append("%s (a PyInstaller archive that could not be read: %s %s)" % (where, type(exc).__name__, str(exc)[:80]))

    def run(self, root: str) -> None:
        for rel, path, is_link in _files(root):
            self._names(rel, rel)
            if is_link:
                self._names(os.readlink(path), "%s (link target)" % rel)
                continue
            self.files += 1
            self.cookie = False
            try:
                with open(path, "rb") as f:
                    head = f.read(4)
                    f.seek(0)
                    self._stream(f, rel)
                    has_cookie = self.cookie
            except OSError as exc:
                self.unsearched.append("%s (%s)" % (rel, exc))
                continue
            if head[:2] == b"PK" and zipfile.is_zipfile(path):
                self._zip(path, rel)
            if has_cookie:
                self._carchive(path, rel)


def search(root: str, needles: list[str]) -> int:
    if not os.path.isdir(root):
        print("SEARCH: NO (%s is not a folder)" % root)
        return 2
    s = Searcher(needles)
    s.run(root)
    for line in s.found:
        print("FOUND %s" % line)
    for line in s.unsearched:
        print("NOT SEARCHED %s" % line)
    print(
        "SEARCHED files=%d zip-members=%d pyinstaller-archives=%d archive-entries=%d empty-namespace-packages=%d needles=%d"
        % (s.files, s.zip_members, s.archives, s.archive_entries, s.empty_entries, len(needles))
    )
    if s.found:
        return 1
    if s.unsearched or s.files == 0:
        return 3
    return 0


def read_plist(path: str, key: str) -> str:
    with open(path, "rb") as f:
        value = plistlib.load(f).get(key)
    return "" if value is None else str(value)


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "digest" and len(args) == 1:
        value, count = digest(args[0])
        print("%s %d" % (value, count))
        return 0
    if cmd == "macho" and len(args) == 1:
        for rel in macho(args[0]):
            print(rel)
        return 0
    if cmd == "search" and len(args) >= 2:
        return search(args[0], args[1:])
    if cmd == "plist" and len(args) == 2:
        print(read_plist(args[0], args[1]))
        return 0
    if cmd == "names" and len(args) == 1:
        for name in sorted(os.listdir(args[0])):
            print(name)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
