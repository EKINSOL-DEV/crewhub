"""CL-406: the sealed, opaque event cursor ("skip to now" without a hint).

The plain cursor of the event routes is an integer: the `seq` of the newest event the caller may
see. A look-back for "now" can show the log's tail (CL-390, CL-404). This token carries two
numbers the client cannot read: `S`, the newest visible `seq`, and `W`, the "checked up to"
watermark: the log's tail at a moment when the server had verified that NO event the caller may see
(under the same filter) lies in `(S, W]`. Resuming from it scans `seq > W`: an exact "now", no
look-back, no window, nothing skipped.

Sealed, not only signed: ChaCha20-Poly1305 with a fresh random nonce per token (two tokens for the
same state differ, so a changing token says nothing about hidden events) and fixed-width fields
(its length says nothing either). The caller (principal) and the filter are the associated data:
another caller's token, or the same caller's token on another filter, does not open.

The key is a LABELLED HMAC-SHA256 of `device-cookie.key` (`derive_key`): never the raw key, with
its own label, so no other use of that key can open or forge a cursor. A rotation of that key
therefore resets every cursor (clients get the usual 410 and resync).

EVERY failure is the same `410 cursor_expired` (a token that does not open: forged, another
caller's, another filter's, an old key, damaged; or a `W` above the log's tail: a restored
backup): nothing tells the reasons apart.
"""

import base64
import binascii
import hashlib
import hmac
import json
import secrets
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from crewhub_loops.api.errors import ApiError

if TYPE_CHECKING:
    from crewhub_loops.api.stream import EventFilter

LABEL = b"crewhub-loops/events-cursor/v1"
VERSION = 1
NONCE_BYTES = 12
MAX_SEQ = 2**62
TOKEN_MAX_CHARS = 128


def expired() -> ApiError:
    """The one answer for every cursor that cannot be used."""
    return ApiError(
        "cursor_expired",
        "The cursor cannot be used: fetch the events again and continue from there",
    )


def derive_key(device_key: bytes) -> bytes:
    """32 bytes from `device-cookie.key` and a label of this use only."""
    return hmac.new(device_key, LABEL, hashlib.sha256).digest()


def context(flt: "EventFilter") -> bytes:
    """What a token is bound to: the caller and everything that decides which events it sees."""
    # The shape the live build (CL-494 step 2) seals: the maker's slot is always there, `null` for
    # everyone but a viewer key with a maker, so a cursor it sealed still opens (no second 410).
    # A cursor of a key with no maker (null) does not open for the same key once it has one.
    # The `ticket=` filter is appended only when set, for the same reason.
    bound: list[object] = [
        flt.viewer_id,
        flt.maker_id,
        flt.project,
        sorted(flt.types),
        flt.for_me,
        flt.notify_for,
        bool(flt.operator),
    ]
    if flt.ticket_id is not None:
        bound.append(["ticket", flt.ticket_id])
    if flt.own_chat:  # a cursor made through the world's origin opens only through it
        bound.append(["own"])
    return json.dumps(bound, separators=(",", ":")).encode()


class CursorBox:
    def __init__(self, key: bytes) -> None:
        self._aead = ChaCha20Poly1305(key)

    def seal(self, flt: "EventFilter", seen: int, checked: int) -> str:
        """The token for `(S, W)` = (`seen`, `checked`); `checked` is never below `seen`."""
        checked = max(checked, seen)
        payload = bytes([VERSION]) + seen.to_bytes(8, "big") + checked.to_bytes(8, "big")
        nonce = secrets.token_bytes(NONCE_BYTES)
        sealed = nonce + self._aead.encrypt(nonce, payload, context(flt))
        return base64.urlsafe_b64encode(sealed).rstrip(b"=").decode("ascii")

    def open(self, token: str, flt: "EventFilter") -> tuple[int, int]:
        """`(S, W)`, or the one `cursor_expired`."""
        try:
            if len(token) > TOKEN_MAX_CHARS or not token.isascii():
                raise expired()
            raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            payload = self._aead.decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], context(flt))
        except (binascii.Error, ValueError, InvalidTag, ApiError):
            raise expired() from None
        if len(payload) != 17 or payload[0] != VERSION:
            raise expired()
        seen, checked = int.from_bytes(payload[1:9], "big"), int.from_bytes(payload[9:17], "big")
        if seen > checked or checked > MAX_SEQ:
            raise expired()
        return seen, checked
