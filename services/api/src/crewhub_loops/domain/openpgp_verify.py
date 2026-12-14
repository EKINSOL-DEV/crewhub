"""CL-248 Q2: verify ONE detached OpenPGP signature (RSA, v4) against ONE pinned public key, with
nothing but the standard library and `cryptography`. It exists so the app can check Anthropic's
signed release manifest itself on a Mac (which has no `gpg`).

FAIL CLOSED on everything not understood. What is accepted, and nothing else:

  the key:        a block of v4 packets (primary RSA key, user ids, signatures, subkeys) whose
                  primary key has the PINNED fingerprint; no revocation signature of any kind in
                  the block; a valid self-certification by the key itself (checked
                  cryptographically) that says the key may sign (key flags) and, when it carries
                  expiry times, is not expired now; a key created in the past;
  the signature:  a v4 detached signature of type 0x00, RSA, SHA-256 or SHA-512, whose hashed area
                  has exactly one creation time (not in the future, not before the key), an issuer
                  that IS the pinned key (the issuer fingerprint, and the key id when given, must
                  match), an expiry time (when present) that has not passed, and no critical
                  subpacket this code does not enforce; it must verify with the pinned key;
  every number:   an MPI whose declared bit length is exactly its real bit length.

Anything that does not parse, is longer than expected or differs is `False`: this function never
raises on bad input and never trusts a key id alone."""

import base64
import hashlib
import struct
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa, utils

MAX_ARMOR = 16 * 1024
CLOCK_SKEW = 24 * 3600
_HASHES = {8: ("sha256", hashes.SHA256), 10: ("sha512", hashes.SHA512)}
# signature types that revoke something: any of them in the pinned key's block is a refusal
_REVOCATIONS = frozenset({0x20, 0x28, 0x30})
_CERTIFICATIONS = frozenset({0x10, 0x11, 0x12, 0x13})
# subpackets this code understands AND enforces in each kind of signature; a CRITICAL subpacket of
# another type is refused (and so is any critical subpacket in the unhashed area)
_ENFORCED_CERT = frozenset({2, 3, 9, 16, 27, 33})  # what a self-certification may mark critical
_ENFORCED_DOCUMENT = frozenset({2, 3, 16, 33})  # what a detached signature may mark critical
_PACKET_TAGS = frozenset({2, 6, 13, 14})


def dearmor(text: str) -> bytes:
    """The binary of an ASCII-armoured block (no checksum line is verified: the signature is)."""
    if len(text) > MAX_ARMOR:
        raise ValueError("too long")
    body = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.startswith(("-----", "=")) and ":" not in line
    ]
    return base64.b64decode("".join(body), validate=True)


def _packet(raw: bytes) -> tuple[int, bytes, bytes]:
    """(tag, body, the rest) of the first packet."""
    if not raw or not raw[0] & 0x80:
        raise ValueError("not a packet")
    if raw[0] & 0x40:  # new format
        tag, length, off = raw[0] & 0x3F, raw[1], 2
        if length >= 192:
            raise ValueError("long length")
    else:  # old format
        tag = (raw[0] >> 2) & 15
        if raw[0] & 3 == 3:
            raise ValueError("indeterminate length")
        size = [1, 2, 4][raw[0] & 3]
        length, off = int.from_bytes(raw[1 : 1 + size], "big"), 1 + size
    if off + length > len(raw):
        raise ValueError("short packet")
    return tag, raw[off : off + length], raw[off + length :]


def _packets(raw: bytes) -> list[tuple[int, bytes]]:
    out: list[tuple[int, bytes]] = []
    while raw:
        tag, body, raw = _packet(raw)
        if tag not in _PACKET_TAGS:
            raise ValueError("a packet this code does not read")
        out.append((tag, body))
    return out


def _mpi(body: bytes, at: int) -> tuple[int, int]:
    """(the number, the offset after it). The declared bit length must be the real one."""
    bits = int.from_bytes(body[at : at + 2], "big")
    size = (bits + 7) // 8
    raw = body[at + 2 : at + 2 + size]
    if bits == 0 or len(raw) != size:
        raise ValueError("bad mpi")
    value = int.from_bytes(raw, "big")
    if value.bit_length() != bits:
        raise ValueError("mpi bit length differs from the number")
    return value, at + 2 + size


def _subpackets(area: bytes) -> list[tuple[int, bool, bytes]]:
    """[(type, critical, data)] of a subpacket area; anything malformed raises."""
    out: list[tuple[int, bool, bytes]] = []
    pos = 0
    while pos < len(area):
        first = area[pos]
        if first < 192:
            length, pos = first, pos + 1
        elif first < 255:
            length, pos = ((first - 192) << 8) + area[pos + 1] + 192, pos + 2
        else:
            length, pos = int.from_bytes(area[pos + 1 : pos + 5], "big"), pos + 5
        if length < 1 or pos + length > len(area):
            raise ValueError("bad subpacket")
        kind = area[pos]
        out.append((kind & 0x7F, bool(kind & 0x80), area[pos + 1 : pos + length]))
        pos += length
    return out


def _u32(data: bytes) -> int:
    if len(data) != 4:
        raise ValueError("bad time")
    return int.from_bytes(data, "big")


class _Sig:
    """The parts of a v4 signature packet this code reads."""

    def __init__(self, body: bytes) -> None:
        if len(body) < 10 or body[0] != 4 or body[2] != 1 or body[3] not in _HASHES:
            raise ValueError("not a v4 RSA signature of a known hash")
        self.kind, self.hash_id = body[1], body[3]
        hashed_len = int.from_bytes(body[4:6], "big")
        self.hashed = body[: 6 + hashed_len]
        self.hashed_subs = _subpackets(body[6 : 6 + hashed_len])
        pos = 6 + hashed_len
        unhashed_len = int.from_bytes(body[pos : pos + 2], "big")
        self.unhashed_subs = _subpackets(body[pos + 2 : pos + 2 + unhashed_len])
        pos += 2 + unhashed_len
        self.check = body[pos : pos + 2]
        self.value, end = _mpi(body, pos + 2)
        if end != len(body) or len(self.check) != 2:
            raise ValueError("trailing bytes")

    def digest(self, signed: bytes) -> bytes:
        name = _HASHES[self.hash_id][0]
        trailer = b"\x04\xff" + struct.pack(">I", len(self.hashed))
        return hashlib.new(name, signed + self.hashed + trailer).digest()

    def one(self, kind: int) -> bytes | None:
        found = [d for k, _c, d in self.hashed_subs if k == kind]
        if len(found) > 1:
            raise ValueError("a subpacket twice")
        return found[0] if found else None

    def issuer_is(self, fingerprint: str) -> bool:
        """The issuer must BE the pinned key: the issuer fingerprint, and the key id (hashed or
        not) when given, must match; at least one of them must be there."""
        ids = {fingerprint[-16:]}
        seen = False
        for kind, _c, data in [*self.hashed_subs, *self.unhashed_subs]:
            if kind == 33:
                if len(data) != 21 or data[0] != 4 or data[1:].hex().upper() != fingerprint:
                    return False
                seen = True
            elif kind == 16:
                if len(data) != 8 or data.hex().upper() not in ids:
                    return False
                seen = True
        return seen

    def times_ok(self, now: float, enforced: frozenset[int]) -> bool:
        """Critical subpackets are all ones this kind of signature enforces, and none is critical in
        the unhashed area; the creation time is there once and is not in the future; an expiry
        time has not passed."""
        if any(c and k not in enforced for k, c, _d in self.hashed_subs):
            return False
        if any(c for _k, c, _d in self.unhashed_subs):
            return False
        created = self.one(2)
        if created is None or _u32(created) > now + CLOCK_SKEW:
            return False
        expires = self.one(3)
        return not (
            expires is not None and _u32(expires) != 0 and _u32(created) + _u32(expires) <= now
        )

    def created(self) -> int:
        created = self.one(2)
        assert created is not None
        return _u32(created)


def _rsa_check(public: rsa.RSAPublicKey, sig: _Sig, signed: bytes) -> bool:
    digest = sig.digest(signed)
    if digest[:2] != sig.check:
        return False
    try:
        public.verify(
            sig.value.to_bytes((public.key_size + 7) // 8, "big"),
            digest,
            padding.PKCS1v15(),
            utils.Prehashed(_HASHES[sig.hash_id][1]()),
        )
    except (InvalidSignature, OverflowError):
        return False
    return True


def key_fingerprint(key_asc: str) -> str:
    """The v4 fingerprint (upper case hex) of the first public key packet of an armoured key."""
    tag, body, _ = _packet(dearmor(key_asc))
    if tag != 6 or body[0] != 4:
        raise ValueError("not a v4 public key")
    return _fingerprint(body)


def _fingerprint(key_body: bytes) -> str:
    material = b"\x99" + struct.pack(">H", len(key_body)) + key_body
    return hashlib.sha1(material).hexdigest().upper()  # noqa: S324 - the format's own fingerprint


def _pinned_key(key_asc: str, fingerprint: str, now: float) -> tuple[rsa.RSAPublicKey, int] | None:
    """The pinned key's public key, only when its whole block is sound (see the module text)."""
    packets = _packets(dearmor(key_asc))
    if not packets or packets[0][0] != 6:
        return None
    key = packets[0][1]
    if key[0] != 4 or key[5] != 1 or _fingerprint(key) != fingerprint:
        return None
    key_created = _u32(key[1:5])
    if key_created > now + CLOCK_SKEW:
        return None
    n, at = _mpi(key, 6)
    e, end = _mpi(key, at)
    if end != len(key):
        return None
    public = rsa.RSAPublicNumbers(e, n).public_key()
    certifications: list[tuple[int, bool]] = []  # (creation time, may sign and not expired)
    uid: bytes | None = None
    for tag, body in packets[1:]:
        if tag == 6:
            return None  # a second primary key packet: not the block that was pinned
        if tag == 13:
            uid = body
        elif tag == 14:
            if not _subkey_ok(body):
                return None
            uid = None  # what follows belongs to the subkey
        elif tag == 2:
            sig = _Sig(body)
            if sig.kind in _REVOCATIONS:
                return None  # a revoked key, or a revoked user id: refused, not weighed
            if sig.kind in _CERTIFICATIONS and uid is not None:
                valid = _certification(public, key, uid, sig, fingerprint, key_created, now)
                if valid is not None:
                    certifications.append(valid)
    if not certifications:
        return None
    newest = max(range(len(certifications)), key=lambda i: (certifications[i][0], i))
    return (
        (public, key_created) if certifications[newest][1] else None
    )  # the newest valid one rules


def _subkey_ok(body: bytes) -> bool:
    """A subkey packet must be well formed (v4, RSA, two exact MPIs): anything else is refused."""
    if len(body) < 6 or body[0] != 4 or body[5] not in (1, 2, 3):
        return False
    _n, at = _mpi(body, 6)
    _e, end = _mpi(body, at)
    return end == len(body)


def _certification(
    public: rsa.RSAPublicKey,
    key: bytes,
    uid: bytes,
    sig: _Sig,
    fingerprint: str,
    key_created: int,
    now: float,
) -> tuple[int, bool] | None:
    """(its creation time, whether it lets the key sign now) when it is a VALID certification by the
    pinned key itself (issuer, times, the cryptographic check); None when it is not valid at all."""
    if (
        not sig.issuer_is(fingerprint)
        or not sig.times_ok(now, _ENFORCED_CERT)
        or sig.created() < key_created
    ):
        return None
    signed = (
        b"\x99" + struct.pack(">H", len(key)) + key + b"\xb4" + struct.pack(">I", len(uid)) + uid
    )
    if not _rsa_check(public, sig, signed):
        return None
    flags = sig.one(27)
    may_sign = flags is not None and bool(flags) and bool(flags[0] & 0x02)
    expires = sig.one(9)
    if expires is not None and _u32(expires) != 0 and key_created + _u32(expires) <= now:
        may_sign = False  # the key has expired
    return sig.created(), may_sign


def verify_detached(
    key_asc: str, sig_asc: str, data: bytes, fingerprint: str, now: float | None = None
) -> bool:
    """True only when `sig_asc` is a valid signature of `data` by the key `key_asc` whose
    fingerprint is exactly `fingerprint`, under the policy in the module text."""
    now = time.time() if now is None else now
    fingerprint = fingerprint.replace(" ", "").upper()
    try:
        pinned = _pinned_key(key_asc, fingerprint, now)
        if pinned is None:
            return False
        public, key_created = pinned
        tag, body, rest = _packet(dearmor(sig_asc))
        if tag != 2 or rest:
            return False
        sig = _Sig(body)
        if (
            sig.kind != 0x00
            or not sig.issuer_is(fingerprint)
            or not sig.times_ok(now, _ENFORCED_DOCUMENT)
            or sig.created() < key_created
        ):
            return False
        return _rsa_check(public, sig, data)
    except (ValueError, IndexError, OverflowError, struct.error):
        return False
