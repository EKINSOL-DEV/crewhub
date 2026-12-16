"""Desktop vendor verification, installation and status checks."""

import base64
import functools
import hashlib
import json
import os
import signal
import stat
import struct
import threading
from pathlib import Path
from typing import Any

import pytest

from owner_id import OWNER_ID

# -- CL-248 Q2: the app installs Claude Code only from a release whose manifest signature verifies -----------------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures" / "claude-release"


def _armor(label: str, raw: bytes) -> str:
    body = base64.b64encode(raw).decode()
    lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
    return f"-----BEGIN PGP {label}-----\n\n{lines}\n=AAAA\n-----END PGP {label}-----\n"


def _mpi(value: int) -> bytes:
    raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
    return struct.pack(">H", value.bit_length()) + raw


def _sub(kind: int, data: bytes, critical: bool = False) -> bytes:
    return bytes([len(data) + 1, kind | (0x80 if critical else 0)]) + data


@functools.cache
def _throwaway_rsa_key() -> Any:
    """CL-466: one throwaway RSA key per run (a 2048-bit key takes 50 to 300 ms to make, and 17 pairs were made per run). It is made here, never read from a file; no test needs a second signer."""
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _pgp_pair(
    manifest: bytes,
    *,
    revoked: bool = False,
    key_flags: int = 0x03,
    key_expires: int | None = None,
    sig_expires: int | None = None,
    issuer: str | None = None,
    critical_unknown: bool = False,
    bad_bits: bool = False,
    created: int = 1_760_000_000,
    later_certs: tuple[tuple[int, int, int | None], ...] = (),
    unhashed_critical: bool = False,
    critical_flags_on_release: bool = False,
    second_primary: bool = False,
    bad_subkey: bool = False,
) -> tuple[str, str, str]:
    """A throwaway RSA key with a self-certification, its armoured block, the armoured detached SHA-512 signature of `manifest`, and the key's fingerprint.
    The options each break one rule of the verifier's policy."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, utils

    private = _throwaway_rsa_key()
    numbers = private.public_key().public_numbers()
    key_body = (
        b"\x04" + struct.pack(">I", 1_700_000_000) + b"\x01" + _mpi(numbers.n) + _mpi(numbers.e)
    )
    fingerprint = (
        hashlib.sha1(b"\x99" + struct.pack(">H", len(key_body)) + key_body).hexdigest().upper()
    )
    fpr_sub = _sub(33, b"\x04" + bytes.fromhex(issuer or fingerprint))

    def sig_packet(
        kind: int, hashed_subs: bytes, signed: bytes, bits_off: int = 0, unhashed: bytes = b""
    ) -> bytes:
        hashed = (
            b"\x04"
            + bytes([kind])
            + b"\x01\x0a"
            + struct.pack(">H", len(hashed_subs))
            + hashed_subs
        )
        digest = hashlib.sha512(
            signed + hashed + b"\x04\xff" + struct.pack(">I", len(hashed))
        ).digest()
        value = int.from_bytes(
            private.sign(digest, padding.PKCS1v15(), utils.Prehashed(hashes.SHA512())), "big"
        )
        mpi = _mpi(value)
        if bits_off:
            mpi = struct.pack(">H", value.bit_length() + bits_off) + mpi[2:]
        body = hashed + struct.pack(">H", len(unhashed)) + unhashed + digest[:2] + mpi
        return b"\x89" + struct.pack(">H", len(body)) + body

    key_packet = b"\x99" + struct.pack(">H", len(key_body)) + key_body
    uid = b"Test Release Signing <test@example.invalid>"
    certification = [
        fpr_sub,
        _sub(2, struct.pack(">I", 1_700_000_100)),
        _sub(27, bytes([key_flags])),
    ]
    if key_expires is not None:
        certification.append(_sub(9, struct.pack(">I", key_expires)))
    block = key_packet + b"\xb4" + bytes([len(uid)]) + uid
    signed_uid = key_packet + b"\xb4" + struct.pack(">I", len(uid)) + uid
    block += sig_packet(0x13, b"".join(certification), signed_uid)
    for when, flags, expires in later_certs:  # a later certification of the same user id
        later = [fpr_sub, _sub(2, struct.pack(">I", when)), _sub(27, bytes([flags]))]
        if expires is not None:
            later.append(_sub(9, struct.pack(">I", expires)))
        block += sig_packet(0x13, b"".join(later), signed_uid)
    if second_primary:
        block += key_packet
    if bad_subkey:
        block += b"\xb8\x05\x04junk"
    if revoked:
        block += sig_packet(0x20, fpr_sub + _sub(2, struct.pack(">I", 1_700_000_200)), key_packet)
    release = [fpr_sub, _sub(2, struct.pack(">I", created))]
    if sig_expires is not None:
        release.append(_sub(3, struct.pack(">I", sig_expires)))
    if critical_unknown:
        release.append(_sub(60, b"x", critical=True))
    if critical_flags_on_release:
        release.append(_sub(27, b"\x03", critical=True))
    signature = sig_packet(
        0x00,
        b"".join(release),
        manifest,
        bits_off=1 if bad_bits else 0,
        unhashed=_sub(60, b"x", critical=True) if unhashed_critical else b"",
    )
    return _armor("PUBLIC KEY BLOCK", block), _armor("SIGNATURE", signature), fingerprint


def test_the_pinned_vendor_key_verifies_the_real_manifest_and_nothing_altered() -> None:
    from crewhub_loops.domain import claude_release_key as pinned
    from crewhub_loops.domain import openpgp_verify as pgp

    manifest = (FIXTURES / "manifest-2.1.301.json").read_bytes()
    signature = (FIXTURES / "manifest-2.1.301.json.sig").read_text()
    assert pgp.key_fingerprint(pinned.RELEASE_KEY_ASC) == pinned.RELEASE_KEY_FINGERPRINT
    ok = pgp.verify_detached(
        pinned.RELEASE_KEY_ASC, signature, manifest, pinned.RELEASE_KEY_FINGERPRINT
    )
    assert ok is True
    assert (
        pgp.verify_detached(
            pinned.RELEASE_KEY_ASC, signature, manifest + b" ", pinned.RELEASE_KEY_FINGERPRINT
        )
        is False
    )
    assert (
        pgp.verify_detached(pinned.RELEASE_KEY_ASC, signature, manifest, "0" * 40) is False
    )  # a key that is not the pinned one
    assert (
        pgp.verify_detached(
            pinned.RELEASE_KEY_ASC, "garbage", manifest, pinned.RELEASE_KEY_FINGERPRINT
        )
        is False
    )
    other_key, other_sig, other_fpr = _pgp_pair(manifest)
    assert (
        pgp.verify_detached(other_key, other_sig, manifest, other_fpr) is True
    )  # the test's own signer works
    assert (
        pgp.verify_detached(other_key, other_sig, manifest, pinned.RELEASE_KEY_FINGERPRINT) is False
    )  # but is not the pinned key


def test_the_verifier_refuses_a_key_or_signature_that_breaks_any_rule_it_enforces() -> None:
    from crewhub_loops.domain import openpgp_verify as pgp

    manifest = b'{"platforms": {}}'

    def verdict(**options: Any) -> bool:
        key, sig, fingerprint = _pgp_pair(manifest, **options)
        return pgp.verify_detached(key, sig, manifest, fingerprint)

    assert verdict() is True  # the baseline: a sound key and a sound signature
    assert (
        verdict(later_certs=((1_700_000_500, 0x03, None),)) is True
    )  # a later certification that still allows signing
    for broken in (
        {"revoked": True},  # a revocation signature in the key block
        {"key_flags": 0x01},  # the key may certify but not sign
        {"key_expires": 1},  # the key expired long ago
        {"sig_expires": 1},  # the signature expired long ago
        {"issuer": "00" * 20},  # the issuer is not the pinned key
        {"critical_unknown": True},  # a critical subpacket nobody enforces
        {"bad_bits": True},  # an MPI whose declared bit length is not its real one
        {"created": 1_600_000_000},  # signed before the key existed
        {"created": 4_000_000_000},  # signed in the future
        {
            "later_certs": ((1_700_000_500, 0x01, None),)
        },  # a later certification withdraws signing: the newest rules
        {
            "later_certs": ((1_700_000_500, 0x03, 1),)
        },  # a later one gives the key a lifetime that ended long ago
        {"unhashed_critical": True},  # a critical subpacket in the unhashed area
        {
            "critical_flags_on_release": True
        },  # critical key flags on a document signature: never enforced there
        {"second_primary": True},  # another primary key packet in the pinned block
        {"bad_subkey": True},  # a malformed subkey packet
    ):
        assert verdict(**broken) is False, broken
    key, sig, fingerprint = _pgp_pair(manifest)
    assert pgp.verify_detached(key, sig, manifest + b"x", fingerprint) is False  # other data


class _World:
    """A fake release server and a fake machine: nothing is downloaded, nothing is run."""

    def __init__(self, tmp: Path, binary: bytes = b"#!/bin/sh\necho 2.1.301\n") -> None:
        from crewhub_loops.domain import claude_install as ci

        self.ci, self.tmp, self.binary = ci, tmp, binary
        self.home = tmp / "home"
        self.home.mkdir(parents=True)
        self.requests: list[str] = []
        self.ran: list[list[str]] = []
        self.mode_at_codesign = -1
        self.codesign_ok, self.install_ok, self.down = True, True, False
        manifest = json.dumps({"version": "2.1.301", "platforms": {"darwin-arm64": {
            "checksum": hashlib.sha256(binary).hexdigest(), "size": len(binary)}}}).encode()  # fmt: skip
        self.base = "https://releases.test/claude-code-releases"
        key, sig, fingerprint = _pgp_pair(manifest)
        self.files = {
            "latest": b"2.1.301\n",
            "2.1.301/manifest.json": manifest,
            "2.1.301/manifest.json.sig": sig.encode(),
        }
        self.release = ci.Release(
            base=self.base, key_asc=key, fingerprint=fingerprint, team_id="ABCDE12345"
        )
        self.env = ci.Env(fetch=self.fetch, fetch_file=self.fetch_file, run=self.run, system="darwin", machine="arm64", geteuid=lambda: 1000, home=self.home)  # fmt: skip

    def fetch(self, base: str, url: str, limit: int, seconds: float) -> bytes:
        self.requests.append(url)
        if self.down:
            raise self.ci.AnswerError("no_network")
        return self.files[url.removeprefix(base + "/")]

    def fetch_file(self, base: str, url: str, target: Path, expected: int, seconds: float) -> None:
        self.requests.append(url)
        target.write_bytes(self.binary_served(expected))

    def binary_served(self, expected: int) -> bytes:
        return self.binary

    def run(self, argv: list[str], timeout: float, env: dict[str, str], cwd: Path) -> int:
        self.ran.append(argv)
        if argv[0].endswith("codesign"):
            self.mode_at_codesign = stat.S_IMODE(
                os.stat(argv[-1]).st_mode
            )  # what the checked file is
            return 0 if self.codesign_ok else 3
        if argv[1:] == ["install"]:
            if self.install_ok:
                target = self.home / ".local" / "bin"
                target.mkdir(parents=True)
                (target / "claude").write_bytes(b"#!/bin/sh\n")
                (target / "claude").chmod(0o755)
            return 0 if self.install_ok else 1
        return 0  # --version

    def go(self) -> str:
        return self.ci.install(self.env, self.tmp / "data", self.release)


def test_the_install_runs_only_after_the_signature_the_checksum_and_the_code_signature_hold(
    tmp_path: Path,
) -> None:
    w = _World(tmp_path)
    assert w.go() == "ok"
    assert w.mode_at_codesign == 0o600  # the file was NOT executable while it was being checked
    assert [u.removeprefix(w.base + "/") for u in w.requests] == ["latest", "2.1.301/manifest.json", "2.1.301/manifest.json.sig", "2.1.301/darwin-arm64/claude"]  # fmt: skip
    kinds = [a[0].rsplit("/", 1)[-1] if a[0].endswith("codesign") else a[1] for a in w.ran]
    assert kinds == [
        "codesign",
        "install",
        "--version",
    ]  # signed first, the vendor's own step once, then the check
    assert '-R=anchor apple generic and certificate leaf[subject.OU] = "ABCDE12345"' in w.ran[0]
    assert not list(
        (tmp_path / "data" / "runtime" / "claude-install").iterdir()
    )  # the temporary folder is gone
    assert w.go() == "already_present" and len(w.requests) == 4  # found: nothing more is requested


def test_every_check_that_fails_stops_the_run_before_anything_is_run(tmp_path: Path) -> None:
    w = _World(tmp_path / "a")
    w.files["2.1.301/manifest.json"] += b" "  # the manifest is not what was signed
    assert w.go() == "bad_signature" and not w.ran and len(w.requests) == 3  # no 250 MB download
    w = _World(tmp_path / "b")
    w.binary_served = lambda expected: b"x" * len(w.binary)  # type: ignore[method-assign]  # same size, other bytes
    assert w.go() == "bad_checksum" and not w.ran
    w = _World(tmp_path / "c")
    w.codesign_ok = False
    assert (
        w.go() == "bad_codesign" and [a[1] for a in w.ran if not a[0].endswith("codesign")] == []
    )  # the vendor's step never ran
    w = _World(tmp_path / "d")
    w.install_ok = False
    assert w.go() == "install_failed"
    w = _World(tmp_path / "e")
    w.down = True
    assert w.go() == "no_network" and not w.ran
    w = _World(tmp_path / "f")
    w.files["latest"] = b"2.1.301 && rm -rf ~"
    assert w.go() == "bad_release" and len(w.requests) == 1
    w = _World(tmp_path / "g")
    w.release = w.ci.Release(
        base=w.base, key_asc=w.release.key_asc, fingerprint=w.release.fingerprint, team_id=""
    )
    assert w.go() == "not_ready" and not w.requests  # no pinned Team ID: nothing is requested
    w = _World(tmp_path / "h")
    w.env.machine = "x86_64-linux"
    assert w.go() == "unsupported" and not w.requests
    w = _World(tmp_path / "i")
    w.env.geteuid = lambda: 0  # never as root
    assert w.go() == "unsupported" and not w.requests
    with pytest.raises(
        w.ci.AnswerError
    ):  # a URL outside the release base is refused before any request
        w.ci.default_fetch("https://a.test/x", "https://b.test/y", 10, 5.0)


def test_the_offer_is_the_platform_and_the_pins_and_a_stale_digest_installs_nothing(
    tmp_path: Path,
) -> None:
    w = _World(tmp_path)
    offered, why = w.ci.offer(w.env, w.release)
    assert (
        why is None
        and offered is not None
        and offered["platform"] == "darwin-arm64"
        and offered["fingerprint"] == w.release.fingerprint
    )
    other = w.ci.Release(
        base=w.base,
        key_asc=w.release.key_asc,
        fingerprint=w.release.fingerprint,
        team_id="ZZZZZ99999",
    )
    assert w.ci.offer(w.env, other)[0]["digest"] != offered["digest"]  # type: ignore[index]  # a changed pin is another offer
    assert w.ci.Release().team_id == "Q6L2SF6YDW"  # the build as shipped pins Anthropic's Team ID


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_the_install_route_is_the_owners_alone_and_a_server_has_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str
) -> None:
    from fastapi.testclient import TestClient

    from crewhub_loops.api.main import create_app
    from crewhub_loops.auth.deps import Principal, current_principal
    from crewhub_loops.domain import claude_install as ci
    from crewhub_loops.settings import Settings

    # Neither the host's architecture nor an existing Claude installation decides the offer.
    env = ci.Env(system=system, machine="arm64", home=tmp_path)
    monkeypatch.setattr(ci, "Env", lambda: env)
    monkeypatch.setattr(ci, "PROGRAM_DIRS", ("~/.local/bin",))
    root = Path(__file__).resolve().parents[3]

    def app_for(command_tool: Path) -> tuple[TestClient, str]:
        settings = Settings(state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "u", config_dir=root / "config", watchdog_mode="off", command_tool=command_tool)  # fmt: skip
        return TestClient(create_app(settings), base_url="http://localhost"), settings.public_url

    owner = Principal(id=OWNER_ID, kind="user", display_name="Owner", via="session", role="admin")
    member = Principal(
        id="member-c", kind="user", display_name="Member C", via="session", role="member"
    )
    agent = Principal(
        id="loop-lead", kind="agent", display_name="loop-lead", via="key", agent_role="lead"
    )
    server, origin = app_for(Path())
    with server:
        server.app.dependency_overrides[current_principal] = lambda: owner  # type: ignore[attr-defined]
        assert (
            server.get("/api/desktop/claude-install").status_code == 404
        )  # not the desktop app: no such road
    app, origin = app_for(tmp_path / "data" / "bin" / "crewhub-sidecar")
    with app:

        def post() -> Any:
            return app.post(
                "/api/desktop/claude-install", json={"digest": "0" * 64}, headers={"origin": origin}
            )

        for who, want in ((member, 403), (agent, 403)):
            app.app.dependency_overrides[current_principal] = lambda who=who: who  # type: ignore[attr-defined]
            assert (
                app.get("/api/desktop/claude-install").status_code == want
                and post().status_code == want
            )
        app.app.dependency_overrides[current_principal] = lambda: owner  # type: ignore[attr-defined]
        got = app.get("/api/desktop/claude-install")
        assert got.status_code == 200 and got.json()["run"]["state"] == "idle"
        if system == "linux":
            assert got.json()["why"] == "unsupported" and got.json()["offer"] is None
        else:
            offer = got.json()["offer"]
            assert got.json()["why"] is None and offer["platform"] == "darwin-arm64"
            assert offer["fingerprint"] == ci.Release().fingerprint
            assert len(offer["digest"]) == 64 and offer["digest"] != "0" * 64
        assert post().status_code == 409  # a digest that is not the offer's installs nothing
        assert not (tmp_path / "data" / "runtime" / "claude-install").exists()
        # the owner's Try again wipes the vendor's time-out word, and nothing else
        status = tmp_path / "data" / "runtime" / "claude-install.json"
        ci.write_state(status, "finished", 1_760_000_000, "timeout_vendor_may_run")
        retry = "/api/desktop/claude-install/retry"
        assert app.post(retry).status_code == 403  # an Origin is required
        for who in (member, agent):
            app.app.dependency_overrides[current_principal] = lambda who=who: who  # type: ignore[attr-defined]
            assert app.post(retry, headers={"origin": origin}).status_code == 403
        app.app.dependency_overrides[current_principal] = lambda: owner  # type: ignore[attr-defined]
        assert status.exists()
        done = app.post(retry, headers={"origin": origin})
        assert (
            done.status_code == 200
            and done.json()["run"]["state"] == "idle"
            and not status.exists()
        )
        ci._MEMORY_HOLD[0] = (
            True  # a held word that never reached the disk is cleared by the same retry
        )
        assert (
            app.post(retry, headers={"origin": origin}).status_code == 200
            and not ci._MEMORY_HOLD[0]
        )
        ci.write_state(status, "finished", 1_760_000_000, "bad_signature")
        assert (
            app.post(retry, headers={"origin": origin}).status_code == 200 and status.exists()
        )  # another word stays


def test_a_slow_run_a_stuck_child_and_a_staging_folder_that_stays_are_all_said_in_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from crewhub_loops.domain import claude_install as ci

    w = _World(tmp_path / "a")
    monkeypatch.setattr(ci, "RUN_SECONDS", 0)  # the whole run has no time left: no request is made
    assert w.go() == "timeout" and not w.requests
    monkeypatch.undo()
    # a folder that cannot be removed: the file in it loses its execute bit, and a good install says so
    w = _World(tmp_path / "b")
    monkeypatch.setattr(ci.shutil, "rmtree", lambda *a, **k: None)
    assert w.go() == "cleanup_failed"
    (left,) = (w.tmp / "data" / "runtime" / "claude-install").iterdir()
    assert stat.S_IMODE((left / "claude").stat().st_mode) == 0o600
    monkeypatch.undo()
    # THE RULE: a signal goes to the child's group only while the child is NOT reaped, on every path
    events: list[Any] = []
    seen: dict[str, Any] = {}
    state: dict[str, Any] = {"slow": False, "waitid": None, "wait_error": False}

    class Child:
        pid = 4242

        def __init__(self, argv: list[str], **kw: Any) -> None:
            seen.update(kw)

        def wait(self, timeout: float | None = None) -> int:
            if state.get("interrupt") and timeout is not None:
                state["interrupt"] = False
                raise KeyboardInterrupt
            if state.get("first_wait_error") and timeout is not None:
                state["first_wait_error"] = False
                raise ChildProcessError
            if timeout is not None and state["slow"]:
                state["slow"] = False  # only the first wait times out: the one after the kill reaps
                raise subprocess.TimeoutExpired("x", timeout)
            if state["wait_error"]:
                raise ChildProcessError
            if "reaped" not in events:  # a reaped child is reaped once (Popen remembers its code)
                events.append("reaped")
            return 7

        def kill(self) -> None:
            events.append("kill-own-child")

    def waitid(*a: Any) -> Any:
        if isinstance(state["waitid"], Exception):
            raise state["waitid"]
        return state["waitid"]

    monkeypatch.setattr(ci.subprocess, "Popen", Child)
    monkeypatch.setattr(ci.os, "killpg", lambda pgid, sig: events.append((pgid, sig)))
    monkeypatch.setattr(ci.os, "waitid", waitid, raising=False)
    monkeypatch.setattr(ci, "_CAN_WAIT_UNREAPED", True)
    with pytest.raises(subprocess.TimeoutExpired):  # a child that never ends: killed, then reaped
        ci.default_run(["/bin/x"], 0.0, {}, tmp_path)
    assert seen["start_new_session"] is True and seen["stdout"] == subprocess.DEVNULL and seen["stderr"] == subprocess.DEVNULL  # fmt: skip
    assert events == [(4242, signal.SIGKILL), "reaped"]  # the group of OUR child, before the reap
    events.clear()
    state["waitid"] = (
        object()
    )  # a clean exit, the zombie still ours: the group is killed first, then reaped, and nothing after
    assert ci.default_run(["/bin/x"], 5.0, {}, tmp_path) == 7
    assert events == [(4242, signal.SIGKILL), "reaped"]
    events.clear()
    state["waitid"] = (
        ChildProcessError()
    )  # somebody else reaped it: NO signal, on no path, and no success
    with pytest.raises(ci.AnswerError):
        ci.default_run(["/bin/x"], 5.0, {}, tmp_path)
    assert not [e for e in events if isinstance(e, tuple)]
    events.clear()
    state["wait_error"] = True  # even the final wait finds nothing to reap: still no signal
    with pytest.raises(ci.AnswerError):
        ci.default_run(["/bin/x"], 5.0, {}, tmp_path)
    assert not [e for e in events if isinstance(e, tuple)]
    state["wait_error"] = False
    # without os.waitid: a clean exit signals nothing; a time-out kills (the child is unreaped), then reaps
    monkeypatch.setattr(ci, "_CAN_WAIT_UNREAPED", False)
    events.clear()
    assert ci.default_run(["/bin/x"], 5.0, {}, tmp_path) == 7 and events == ["reaped"]
    events.clear()
    state["slow"] = True
    with pytest.raises(
        subprocess.TimeoutExpired
    ):  # the group is NOT signalled: only our own child, through Popen
        ci.default_run(["/bin/x"], 0.0, {}, tmp_path)
    assert events == ["kill-own-child", "reaped"]
    events.clear()
    state["interrupt"] = (
        True  # an interruption inside wait(), possibly after it reaped: no signal to the group, ever
    )
    with pytest.raises(KeyboardInterrupt):
        ci.default_run(["/bin/x"], 5.0, {}, tmp_path)
    assert not [e for e in events if isinstance(e, tuple)]
    state["interrupt"] = False
    events.clear()
    state["first_wait_error"] = True  # wait() says there is no child: nothing is signalled
    with pytest.raises(ChildProcessError):
        ci.default_run(["/bin/x"], 5.0, {}, tmp_path)
    assert not [e for e in events if isinstance(e, tuple)]


def test_a_trickling_download_hits_its_total_deadline_and_a_failed_cleanup_is_always_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from crewhub_loops.domain import claude_install as ci

    closed = threading.Event()
    shutdowns: list[int] = []

    class Sock:
        def shutdown(self, how: int) -> None:
            shutdowns.append(how)
            closed.set()

        def close(self) -> None:
            return None

    class Reply:
        status = 200

        def read(self, n: int) -> bytes:
            closed.wait(
                5
            )  # stuck in a chunk-size line, a header, a body: only the watchdog can end this
            raise OSError("closed")

    class Conn:
        def __init__(self, *a: Any, **k: Any) -> None:
            self.sock = Sock()

        def connect(self) -> None:
            return None

        def request(self, *a: Any, **k: Any) -> None:
            return None

        def getresponse(self) -> Reply:
            return Reply()

        def close(self) -> None:
            return None

    monkeypatch.setattr(ci.http.client, "HTTPSConnection", Conn)
    with pytest.raises(ci.AnswerError) as slow:
        ci.default_fetch(ci.BASE_URL, ci.BASE_URL + "/x", 10**9, 0.005)
    assert slow.value.word == "timeout" and shutdowns  # the socket was shut from the outside
    closed.clear()
    with pytest.raises(ci.AnswerError) as slow_file:
        ci.default_fetch_file(ci.BASE_URL, ci.BASE_URL + "/x", tmp_path / "f", 10**9, 0.005)
    assert slow_file.value.word == "timeout"
    closed.clear()
    handed: list[Any] = []

    class HandOver(
        Conn
    ):  # HTTP/1.0 or `Connection: close`: http.client gives the socket to the response
        def getresponse(self) -> Reply:
            handed.append(self.sock)
            self.sock = None  # type: ignore[assignment]
            return Reply()

    monkeypatch.setattr(ci.http.client, "HTTPSConnection", HandOver)
    with pytest.raises(ci.AnswerError) as taken:
        ci.default_fetch(ci.BASE_URL, ci.BASE_URL + "/x", 10**9, 0.005)
    assert taken.value.word == "timeout" and shutdowns  # the watchdog held the socket itself
    monkeypatch.setattr(ci.http.client, "HTTPSConnection", Conn)
    Reply.status = 302  # a redirect is an answer, never followed
    with pytest.raises(ci.AnswerError) as moved:
        ci.default_fetch(ci.BASE_URL, ci.BASE_URL + "/x", 10, 5.0)
    assert moved.value.word == "no_network"
    for outside in (
        "https://a.test",
        "https://downloads.claude.ai.evil.test",
        "http://localhost:80",
        "http://10.0.0.1:80",
        "http://127.0.0.1.evil.test:80",
    ):
        with pytest.raises(
            ci.AnswerError
        ) as refused_base:  # use-time: only the pinned base, or http to the literal 127.0.0.1 / ::1
            ci.default_fetch(outside, outside + "/x", 10, 5.0)
        assert refused_base.value.word == "unknown"
    for bad in (
        "https://downloads.claude.ai/claude-code-releases",
        "http://localhost:80",
        "http://10.0.0.1:80",
        "https://127.0.0.1:80",
    ):
        with pytest.raises(ValueError):  # parse-time: the lab seam never points outside
            ci.configure(ci.Release(base=bad))
    assert ci.current_release() == ci.Release()
    with pytest.raises(ci.AnswerError) as plain:  # plain http only to this machine
        ci.default_fetch("http://a.test", "http://a.test/x", 10, 5.0)
    assert plain.value.word == "unknown"
    monkeypatch.undo()
    # an exception nobody expected: the staging folder is still taken apart, and the answer is one word
    w = _World(tmp_path / "a")

    def boom(*a: Any, **k: Any) -> str:
        a[5].work = ci._work_folder(a[1])
        (a[5].work / "claude").write_bytes(b"x")
        raise RuntimeError("unexpected")

    monkeypatch.setattr(ci, "_install", boom)
    assert w.go() == "unknown"
    assert not list((tmp_path / "a" / "data" / "runtime" / "claude-install").iterdir())
    monkeypatch.undo()
    # a failure of the run AND a folder that cannot be removed: the second is what is said
    w = _World(tmp_path / "b")
    w.codesign_ok = False
    monkeypatch.setattr(ci.shutil, "rmtree", lambda *a, **k: None)
    assert w.go() == "cleanup_failed"


def test_a_timed_out_vendor_step_stays_until_the_owner_retries_and_survives_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    import time

    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.domain import claude_install as ci
    from crewhub_loops.settings import Settings

    w = _World(tmp_path / "a")
    real_run = w.run

    def run(argv: list[str], timeout: float, env: dict[str, str], cwd: Path) -> int:
        if argv[1:] == ["install"]:
            raise subprocess.TimeoutExpired(argv, timeout)
        return real_run(argv, timeout, env, cwd)

    w.env.run = run
    assert w.go() == "timeout_vendor_may_run"  # not a silent failure: it may still be running
    monkeypatch.setattr(
        ci.shutil, "rmtree", lambda *a, **k: None
    )  # and a failed cleanup does not replace it
    w2 = _World(tmp_path / "c")
    w2.env.run = run
    assert w2.go() == "timeout_vendor_may_run"
    monkeypatch.undo()
    settings = Settings(state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "u", command_tool=tmp_path / "data" / "bin" / "crewhub-sidecar")  # fmt: skip
    path = ci.status_path(settings)
    for age in (0, 7 * 3600, 30 * 24 * 3600):  # no time limit: the word stands however old it is
        ci.write_state(path, "finished", int(time.time()) - age, "timeout_vendor_may_run")
        with pytest.raises(ApiError) as refused:  # no second install, nothing piles up
            ci.start(settings, None, None, OWNER_ID, "0" * 64, w.env)  # type: ignore[arg-type]
        assert refused.value.code == "timeout_vendor_may_run" or refused.value.code == "stale"
    offered, _why = ci.offer(w.env, w.release)
    assert offered is not None
    monkeypatch.setattr(ci, "offer", lambda env, release=None: (offered, None))
    with pytest.raises(
        ApiError
    ) as held:  # the digest is right: only the status refuses (and under the lock)
        ci.start(settings, None, None, OWNER_ID, offered["digest"], w.env)  # type: ignore[arg-type]
    assert held.value.code == "timeout_vendor_may_run"
    assert (
        ci.read_state(path, False)["answer"] == "timeout_vendor_may_run"
    )  # the refusal did not touch the word
    # a restart is a new process reading the same file: still there
    assert ci.current_run(settings)["answer"] == "timeout_vendor_may_run"


def test_the_vendor_status_fails_closed_when_the_cleanup_raises_the_status_is_unreadable_or_the_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    import time

    from crewhub_loops.api.errors import ApiError
    from crewhub_loops.domain import claude_install as ci
    from crewhub_loops.settings import Settings

    w = _World(tmp_path / "a")
    real_run = w.run

    def run(argv: list[str], timeout: float, env: dict[str, str], cwd: Path) -> int:
        if argv[1:] == ["install"]:
            raise subprocess.TimeoutExpired(argv, timeout)
        return real_run(argv, timeout, env, cwd)

    w.env.run = run

    def boom(*a: Any, **k: Any) -> bool:
        raise PermissionError("exists() failed")

    monkeypatch.setattr(ci, "_remove_work", boom)  # a cleanup that RAISES must not replace the word
    assert w.go() == "timeout_vendor_may_run"
    monkeypatch.undo()
    settings = Settings(state_dir=tmp_path, db_path=Path(":memory:"), uploads_dir=tmp_path / "u", command_tool=tmp_path / "data" / "bin" / "crewhub-sidecar")  # fmt: skip
    path = ci.status_path(settings)
    held = ci.VENDOR_WORD
    assert ci.read_state(path, False)["state"] == "idle"  # no file at all: nothing is held
    path.parent.mkdir(parents=True)
    path.write_text("{not json")  # an unreadable status after a restart: held
    assert ci.read_state(path, False)["answer"] == held
    path.write_text("x" * 100_000)
    assert ci.read_state(path, False)["answer"] == held
    ci.write_state(
        path, "running", int(time.time())
    )  # a run that never finished (the app stopped mid-install): held
    assert (
        ci.read_state(path, False)["answer"] == held
        and ci.read_state(path, True)["state"] == "running"
    )
    ci.write_state(
        path, "finished", int(time.time()), "bad_signature"
    )  # an ordinary finished word is not
    assert ci.read_state(path, False)["answer"] == "bad_signature"
    path.unlink()
    # the write of the vendor word FAILS: the hold stays in memory and start refuses
    offered, _why = ci.offer(w.env, w.release)
    assert offered is not None
    monkeypatch.setattr(ci, "offer", lambda env, release=None: (offered, None))

    def no_write(*a: Any, **k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ci, "write_state", no_write)
    ci._finish(settings, None, None, OWNER_ID, 1_760_000_000, held)  # type: ignore[arg-type]  # the audit write fails too: logged, not raised
    monkeypatch.undo()
    monkeypatch.setattr(ci, "offer", lambda env, release=None: (offered, None))
    assert ci.current_run(settings)["answer"] == held
    with pytest.raises(ApiError) as refused:
        ci.start(settings, None, None, OWNER_ID, offered["digest"], w.env)  # type: ignore[arg-type]
    assert refused.value.code == held
    ci._MEMORY_HOLD[0] = False  # (the owner's retry clears it; the route test covers the file)


def test_a_version_check_that_times_out_is_the_vendor_hold_not_a_plain_timeout(
    tmp_path: Path,
) -> None:
    import subprocess

    w = _World(tmp_path)
    real_run = w.run

    def run(argv: list[str], timeout: float, env: dict[str, str], cwd: Path) -> int:
        if argv[1:] == ["--version"]:
            raise subprocess.TimeoutExpired(
                argv, timeout
            )  # the vendor's binary was started and did not answer
        return real_run(argv, timeout, env, cwd)

    w.env.run = run
    assert (
        w.go() == "timeout_vendor_may_run"
    )  # a vendor process may still run: held, never `timeout`
