"""The plugin secrets (CL-259 step 3): set, replace, remove, and open for the one plugin that
declared the name. Never read back by any route.

- The values are AES-256-GCM ciphertext in `plugin_secrets` (core migration 057): a fresh random
  12-byte nonce for every write, the associated data `plugin-secrets/v1/<plugin>/<name>` (a row
  cannot be moved to another plugin or name). Nothing falls back to plain text.
- The key is a file the operator places (Linux) or the Mac installer makes: 32 random bytes. It is
  read HERE and nowhere else, opened without following a link, and must be a regular file of exactly
  32 bytes that no group or other can WRITE (inside the container the read bits of a bind mount are
  not ours to judge; the strict 0400 is checked on the host by the installer). Until a good key has
  been read it is looked for again on every use, so placing the file needs no restart; once read it
  is kept in memory.
- Neither the key nor an opened value is in the `repr()` or `str()` of anything made here, in an
  error, in a log line or in an audit row (`{plugin, name}` only)."""

import logging
import os
import stat
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.plugins import SecretOut
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import audit
from crewhub_loops.domain.agent_access import require_human_admin
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.errors import PluginError
from crewhub_loops.timeutil import now_iso

logger = logging.getLogger(__name__)

KEY_BYTES = 32
NONCE_BYTES = 12
MAX_VALUE_BYTES = 4096  # a value is at most this many BYTES of UTF-8
LENGTH_BYTES = 2  # a fixed-width big-endian length in front of the value
FRAMED_BYTES = LENGTH_BYTES + MAX_VALUE_BYTES  # EVERY plaintext has exactly this size
TOO_LONG = f"A secret is at most {MAX_VALUE_BYTES} bytes."
KeyState = Literal["ready", "missing", "unusable"]

NO_KEY = "The operator has not placed the plugin secrets key yet, so no secret can be saved."
BAD_KEY = (
    "The plugin secrets key file is not usable: it must be a regular file of exactly 32 bytes"
    " that only its owner can write."
)


class Key:
    """The key bytes. Its repr and str are fixed words; it is not copied or pickled by accident."""

    __slots__ = ("_bytes",)

    def __init__(self, material: bytes) -> None:
        self._bytes = material

    def __repr__(self) -> str:
        return "<plugin secrets key>"

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("the plugin secrets key is not copied")

    def cipher(self) -> AESGCM:
        return AESGCM(self._bytes)


def _associated(plugin_id: str, name: str) -> bytes:
    return f"plugin-secrets/v1/{plugin_id}/{name}".encode()


def _pad(raw: bytes) -> bytes:
    """`raw` (at most MAX_VALUE_BYTES) as: its length (2 bytes, big endian), the bytes, then zero
    bytes up to EXACTLY FRAMED_BYTES. Every value is the same size, so the ciphertext length says
    nothing about the value."""
    return len(raw).to_bytes(LENGTH_BYTES, "big") + raw + b"\0" * (MAX_VALUE_BYTES - len(raw))


def _unpad(framed: bytes) -> str:
    """The value, only from exactly well-formed framing: the size is FRAMED_BYTES, the length is at
    most MAX_VALUE_BYTES, every byte after the value is zero. Anything else raises ValueError."""
    if len(framed) != FRAMED_BYTES:
        raise ValueError("bad size")
    size = int.from_bytes(framed[:LENGTH_BYTES], "big")
    if size > MAX_VALUE_BYTES:
        raise ValueError("bad length")
    body = framed[LENGTH_BYTES:]
    if any(body[size:]):
        raise ValueError("bad padding")
    return body[:size].decode("utf-8")


def read_key_file(path: Path) -> tuple[KeyState, Key | None]:
    """`("ready", key)`, `("missing", None)` when there is no file, `("unusable", None)` for a link,
    a non-regular file, a wrong size or a mode a group or other can write. Never raises, never says
    why beyond that, never carries the bytes into a message."""
    if sys.platform == "win32":
        return _read_key_file_windows(path)  # Windows only (CL-457)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return "missing", None
    except OSError:  # a link (ELOOP), no permission, a directory...
        return "unusable", None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size != KEY_BYTES
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            return "unusable", None
        material = os.read(fd, KEY_BYTES + 1)
    except OSError:
        return "unusable", None
    finally:
        os.close(fd)
    if len(material) != KEY_BYTES:
        return "unusable", None
    return "ready", Key(material)


def _read_key_file_windows(path: Path) -> tuple[KeyState, Key | None]:
    """Windows only (CL-457): `read_key_file` without O_NOFOLLOW (Windows has none): the name is
    looked at with lstat (a reparse point, a link or a junction, is unusable, never followed) and
    the opened file must be that very file (same volume and file index). O_BINARY: the C runtime's
    text mode would change the bytes. NOT CHECKED: the mode (there are no mode bits on Windows; the
    file lies in the data folder, under the user's own profile)."""
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    try:
        seen = os.lstat(path)
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "unusable", None
    if seen.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return "unusable", None
    if not stat.S_ISREG(seen.st_mode):
        return "unusable", None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except OSError:
        return "unusable", None
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != (seen.st_dev, seen.st_ino) or info.st_size != KEY_BYTES:
            return "unusable", None
        material = os.read(fd, KEY_BYTES + 1)
    except OSError:
        return "unusable", None
    finally:
        os.close(fd)
    if len(material) != KEY_BYTES:
        return "unusable", None
    return "ready", Key(material)


class SecretStore:
    def __init__(self, db: Database, bus: Bus | None, key_file: Path) -> None:
        self._db = db
        self._bus = bus
        self._key_file = key_file
        self._key: Key | None = None

    def __repr__(self) -> str:
        return "<SecretStore>"

    def _load(self) -> tuple[KeyState, Key | None]:
        if self._key is not None:
            return "ready", self._key
        state, key = read_key_file(self._key_file)
        self._key = key
        return state, key

    def key_state(self) -> KeyState:
        return self._load()[0]

    def _require_key(self) -> Key:
        state, key = self._load()
        if key is None:
            raise ApiError(
                "plugin_secrets_unavailable", NO_KEY if state == "missing" else BAD_KEY, status=409
            )
        return key

    def _open(self, key: Key, plugin_id: str, name: str, row: Any) -> str | None:
        try:
            raw = key.cipher().decrypt(
                bytes(row["nonce"]), bytes(row["ciphertext"]), _associated(plugin_id, name)
            )
            return _unpad(raw)
        except (InvalidTag, UnicodeDecodeError, ValueError):
            return None

    def status(self, reader: Reader, plugin_id: str, names: list[str]) -> list[SecretOut]:
        """The declared names with their state. With no usable key every one shows Missing (nothing
        can be saved or used). A value is opened in memory only to tell `unreadable` from
        `present`."""
        state, key = self._load()
        out: list[SecretOut] = []
        for name in names:
            row = (
                reader.query_one(
                    "SELECT nonce, ciphertext, updated_at, updated_by FROM plugin_secrets"
                    " WHERE plugin_id = ? AND name = ?",
                    (plugin_id, name),
                )
                if key is not None
                else None
            )
            if row is None:
                out.append(SecretOut(name=name, state="missing"))
                continue
            readable = self._open(key, plugin_id, name, row) is not None  # type: ignore[arg-type]
            out.append(
                SecretOut(
                    name=name,
                    state="present" if readable else "unreadable",
                    updated_at=row["updated_at"],
                    updated_by=row["updated_by"],
                )
            )
        return out

    def stored(self, reader: Reader) -> list[tuple[str, str]]:
        """Every stored secret as (plugin id, name), by name; nothing of a value is read."""
        rows = reader.query("SELECT plugin_id, name FROM plugin_secrets ORDER BY plugin_id, name")
        return [(str(r["plugin_id"]), str(r["name"])) for r in rows]

    def set(self, plugin_id: str, name: str, value: str, *, actor_id: str) -> None:
        """A human admin saves a value (the caller checked the name is declared)."""
        raw = value.encode("utf-8")
        if len(raw) > MAX_VALUE_BYTES:  # bytes after encoding, not characters
            raise ApiError("validation_error", TOO_LONG)
        key = self._require_key()
        nonce = os.urandom(NONCE_BYTES)
        sealed = key.cipher().encrypt(nonce, _pad(raw), _associated(plugin_id, name))
        with write_tx(self._db, self._bus) as tx:
            require_human_admin(tx, actor_id)
            tx.execute(
                "INSERT INTO plugin_secrets"
                " (plugin_id, name, nonce, ciphertext, updated_at, updated_by)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (plugin_id, name) DO UPDATE SET nonce = excluded.nonce,"
                " ciphertext = excluded.ciphertext, updated_at = excluded.updated_at,"
                " updated_by = excluded.updated_by",
                (plugin_id, name, nonce, sealed, now_iso(), actor_id),
            )
            audit.record(
                tx,
                actor_id=actor_id,
                action="plugins.secret.set",
                target_id=plugin_id,
                outcome="set",
                evidence={"plugin": plugin_id, "name": name},
            )

    def remove(self, plugin_id: str, name: str, *, actor_id: str) -> None:
        """A human admin removes a value: the row is deleted (404 when there is none). Works without
        a key too: removing needs no key."""
        with write_tx(self._db, self._bus) as tx:
            require_human_admin(tx, actor_id)
            gone = tx.execute(
                "DELETE FROM plugin_secrets WHERE plugin_id = ? AND name = ?", (plugin_id, name)
            )
            if gone.rowcount == 0:
                raise ApiError("not_found", "That secret is not set")
            audit.record(
                tx,
                actor_id=actor_id,
                action="plugins.secret.remove",
                target_id=plugin_id,
                outcome="removed",
                evidence={"plugin": plugin_id, "name": name},
            )

    def reader_for(self, plugin_id: str, declared: Iterable[str]) -> Callable[[str], str | None]:
        """The ONE handle a plugin gets (`ctx.secret`): a function bound NOW to this plugin's id and
        its declared names. It takes a name, refuses one the plugin did not declare, and returns the
        value or None. The context holds nothing else of the store: no store, no key, no path.

        This removes the handle; it is not a wall. Trusted Python in the API process can still
        inspect this function's closure, import the server's modules and reach the app state, so a
        plugin is read like any pull request before it is installed."""
        allowed = frozenset(declared)

        def secret(name: str) -> str | None:
            if name not in allowed:
                raise PluginError(
                    f"plugin {plugin_id}: {name!r} is not a secret it declares in plugin.json"
                )
            return self.value(plugin_id, name)

        return secret

    def value(self, plugin_id: str, name: str) -> str | None:
        """The value for the plugin that declared the name (the context checks that); None when it
        is not set, there is no usable key, or the key cannot open it."""
        _, key = self._load()
        if key is None:
            return None
        row = self._db.query_one(
            "SELECT nonce, ciphertext FROM plugin_secrets WHERE plugin_id = ? AND name = ?",
            (plugin_id, name),
        )
        if row is None:
            return None
        opened = self._open(key, plugin_id, name, row)
        if opened is None:
            logger.warning(
                "plugin %s: the secret %s cannot be opened with the current key", plugin_id, name
            )
        return opened
