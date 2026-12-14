"""A pure-Python stand-in for the app's verifier, for TESTS ONLY: `minisign-verify` 0.2.4 as `tauri-plugin-updater` 2.9.0 calls it
(`PublicKey::decode` of the base64-decoded `pubkey`, `Signature::decode` of the base64-decoded `signature`, `verify(data, sig, allow_legacy=true)`).
It follows the crate's source line by line (key id, `Ed`/`ED` algorithm, BLAKE2b-512 prehash, the global signature over signature + trusted comment).
It is NOT the real verifier and proves only that the bytes fit the crate's documented format; the real crate was read, not run (no Rust toolchain here)."""

import base64
import hashlib

P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
SQRT_M1 = pow(2, (P - 1) // 4, P)


def _recover_x(y: int, sign: int) -> int | None:
    xx = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    x = pow(xx, (P + 3) // 8, P)
    if (x * x - xx) % P:
        x = x * SQRT_M1 % P
    if (x * x - xx) % P:
        return None
    return P - x if x & 1 != sign else x


BY = 4 * pow(5, P - 2, P) % P
B = (_recover_x(BY, 0) or 0, BY, 1, (_recover_x(BY, 0) or 0) * BY % P)


def _add(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    a, b = (p[1] - p[0]) * (q[1] - q[0]) % P, (p[1] + p[0]) * (q[1] + q[0]) % P
    c, d = 2 * p[3] * q[3] * D % P, 2 * p[2] * q[2] % P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % P, g * h % P, f * g % P, e * h % P


def _mul(s: int, p: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _decode_point(raw: bytes) -> tuple[int, int, int, int] | None:
    y = int.from_bytes(raw, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % P)


def ed25519_verify(message: bytes, public: bytes, signature: bytes) -> bool:
    point, r_point = _decode_point(public), _decode_point(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if point is None or r_point is None or s >= L:
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % L
    left, right = _mul(s, B), _add(r_point, _mul(k, point))
    return (left[0] * right[2] - right[0] * left[2]) % P == 0 and (
        left[1] * right[2] - right[1] * left[2]
    ) % P == 0


def _encode_point(point: tuple[int, int, int, int]) -> bytes:
    zi = pow(point[2], P - 2, P)
    x, y = point[0] * zi % P, point[1] * zi % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _expand(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    return (int.from_bytes(h[:32], "little") & ((1 << 254) - 8)) | (1 << 254), h[32:]


def ed25519_public(seed: bytes) -> bytes:
    return _encode_point(_mul(_expand(seed)[0], B))


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _expand(seed)
    public = ed25519_public(seed)
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % L
    big_r = _encode_point(_mul(r, B))
    k = int.from_bytes(hashlib.sha512(big_r + public + message).digest(), "little") % L
    return big_r + ((r + k * a) % L).to_bytes(32, "little")


def minisign_pub_text(seed: bytes, key_id: bytes) -> str:
    """The text of a minisign public key file for a key made in a test (never a real key)."""
    return (
        "untrusted comment: minisign public key test\n"
        + base64.b64encode(b"Ed" + key_id + ed25519_public(seed)).decode()
        + "\n"
    )


def minisign_sign(seed: bytes, key_id: bytes, data: bytes, trusted_comment: str) -> str:
    """What the stock `minisign -S` writes (prehashed `ED`), made in Python for a key made in a test."""
    signature = ed25519_sign(seed, hashlib.blake2b(data).digest())
    global_signature = ed25519_sign(seed, signature + trusted_comment.encode())
    return (
        "untrusted comment: signature from minisign secret key\n"
        + base64.b64encode(b"ED" + key_id + signature).decode()
        + f"\ntrusted comment: {trusted_comment}\n"
        + base64.b64encode(global_signature).decode()
        + "\n"
    )


def minisign_verify(data: bytes, signature_text: str, pub_text: str) -> bool:
    """`tauri_verify` with the two texts already decoded (what `minisign -V -p -x -m` is given)."""
    return tauri_verify(
        data,
        base64.b64encode(signature_text.encode()).decode(),
        base64.b64encode(pub_text.encode()).decode(),
    )


def tauri_verify(data: bytes, signature_b64: str, pubkey_b64: str) -> bool:
    """`verify_signature(data, release_signature, pub_key)` of the plugin: both arguments are base64 of the minisign FILE text."""
    try:
        pub_lines = base64.b64decode(pubkey_b64, validate=True).decode().splitlines()
        sig_lines = base64.b64decode(signature_b64, validate=True).decode().splitlines()
        pub = base64.b64decode(pub_lines[1], validate=True)
        sig1, sig2 = (
            base64.b64decode(sig_lines[1], validate=True),
            base64.b64decode(sig_lines[3], validate=True),
        )
        trusted = sig_lines[2]
    except (ValueError, IndexError):
        return False
    if (
        len(pub) != 42
        or len(sig1) != 74
        or len(sig2) != 64
        or not trusted.startswith("trusted comment: ")
    ):
        return False
    if pub[:2] not in (b"Ed", b"ED") or sig1[:2] not in (b"Ed", b"ED") or pub[2:10] != sig1[2:10]:
        return False
    body = hashlib.blake2b(data).digest() if sig1[:2] == b"ED" else data
    if not ed25519_verify(body, pub[10:], sig1[10:]):
        return False
    return ed25519_verify(sig1[10:] + trusted[len("trusted comment: ") :].encode(), pub[10:], sig2)
