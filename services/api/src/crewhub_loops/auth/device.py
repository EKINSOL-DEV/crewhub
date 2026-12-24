"""Device cookies for login pacing (PLAN §7).

After a successful login the browser gets `chl_device`: an HMAC-SHA256 signed token
`v1.<b64 payload>.<b64 mac>`, payload `<user id>|<random nonce>|<issued-at unix s>`. A login for
user U that carries a valid, unexpired, unlocked device cookie FOR U is paced on its own
per-nonce bucket instead of the account's shared (untrusted) one, so a guesser without that
cookie can never use up the owner's attempts. A nonce that fails `MAX_FAILURES` times in a
row is locked (bounded table): the cookie then counts as no cookie at all.

The cookie grants no access. The signing key is 32 random bytes in `state_dir/device-cookie.key`
(0600), created on first start and never logged. Deleting the file invalidates every device
cookie (they fall back to the untrusted path; nothing else breaks).
"""

import base64
import binascii
import contextlib
import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from crewhub_loops.fault_record import outside

log = logging.getLogger(__name__)

DEVICE_COOKIE_NAME = "chl_device"
DEVICE_COOKIE_PATH = "/api/auth"
DEVICE_TTL_S = 365 * 24 * 3600
MAX_DEVICE_TOKEN_LEN = 256
MAX_LOCKED_NONCES = 50_000
KEY_FILE = "device-cookie.key"
KEY_BYTES = 32
_VERSION = "v1"
_FUTURE_SKEW_S = 300


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def load_or_create_key(state_dir: Path) -> bytes:
    """The signing key from `state_dir/device-cookie.key`, created (0600) when missing.

    Creation is atomic: a fully written temp file is hard-linked into place, so a concurrent
    starter never reads a half-written key.
    """
    outside()
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / KEY_FILE
    for _ in range(3):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            pass
        else:
            if len(raw) >= KEY_BYTES:
                return raw[:KEY_BYTES]
            log.warning("auth: %s is too short; replacing it", KEY_FILE)
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        tmp = state_dir / f".{KEY_FILE}.{secrets.token_hex(8)}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(secrets.token_bytes(KEY_BYTES))
                fh.flush()
                os.fsync(fh.fileno())
            with contextlib.suppress(FileExistsError):  # another starter won: use theirs
                os.link(tmp, path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                tmp.unlink()
    raise RuntimeError(f"auth: could not create {path}")


class DeviceCookies:
    """Signs and checks device tokens and keeps the bounded table of locked nonces."""

    def __init__(
        self,
        key: bytes,
        *,
        ttl_s: float = DEVICE_TTL_S,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = key
        self._ttl_s = ttl_s
        self._now = wall_clock
        self._locked: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def _mac(self, payload: bytes) -> bytes:
        return hmac.new(self._key, payload, hashlib.sha256).digest()

    def issue(self, user_id: str, nonce: str | None = None) -> tuple[str, str]:
        """A fresh token for `user_id` (keeping `nonce` when given): `(token, nonce)`."""
        nonce = nonce or secrets.token_urlsafe(16)
        payload = f"{user_id}|{nonce}|{int(self._now())}".encode()
        return f"{_VERSION}.{_b64e(payload)}.{_b64e(self._mac(payload))}", nonce

    def nonce_for(self, token: str | None, user_id: str) -> str | None:
        """The nonce of `token` if it is well formed, correctly signed, unexpired, unlocked and
        issued to exactly `user_id`; else `None` (treat as no cookie)."""
        if not token or len(token) > MAX_DEVICE_TOKEN_LEN:
            return None
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != _VERSION:
            return None
        try:
            payload, mac = _b64d(parts[1]), _b64d(parts[2])
        except (binascii.Error, ValueError):
            return None
        if not hmac.compare_digest(mac, self._mac(payload)):
            return None
        try:
            uid, nonce, issued = payload.decode("ascii").split("|")
            issued_at = int(issued)
        except ValueError:
            return None
        if uid != user_id or not nonce:
            return None
        now = self._now()
        if issued_at > now + _FUTURE_SKEW_S or now - issued_at > self._ttl_s:
            return None
        return None if self.locked(nonce) else nonce

    def lock(self, nonce: str) -> None:
        with self._lock:
            self._locked[nonce] = self._now()
            self._locked.move_to_end(nonce)
            while len(self._locked) > MAX_LOCKED_NONCES:
                self._locked.popitem(last=False)

    def locked(self, nonce: str) -> bool:
        with self._lock:
            at = self._locked.get(nonce)
            if at is None:
                return False
            if self._now() - at > self._ttl_s:  # no token that old can still be valid
                del self._locked[nonce]
                return False
            return True

    def locked_count(self) -> int:
        with self._lock:
            return len(self._locked)
