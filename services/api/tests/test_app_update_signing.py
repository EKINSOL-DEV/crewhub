"""CL-297 S9a: the pure checks of the update tools, in the fast set: no process is started (minisign is a fake that does real Ed25519 in Python, see
`minisign_emulation`), nothing waits, every key is made here. The checks that need a REAL child (real minisign on a pty, the publish script against
a stub curl, a fake minisign on the PATH) live in `scripts/prove-app-update-tools.sh`, which a person runs by hand; see docs/release.md."""

import base64
import functools
import gzip
import hashlib
import importlib.util
import io
import json
import os
import plistlib
import re
import signal
import stat
import struct
import subprocess
import tarfile
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from minisign_emulation import minisign_pub_text, minisign_sign, minisign_verify, tauri_verify
from owner_id import OWNER_ID
from public_copy import private_path

LOW_OPS, LOW_MEM = (
    32_768,
    1 << 20,
)  # the cheapest scrypt there is (N=1024): the tests never run the production cost
PASSPHRASE = "throwaway-passphrase-never-seen"  # typed by nobody here: the assertion is that no child argv/env holds anything like it


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        name.replace("-", "_"), private_path(f"scripts/{name}.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="us")
def signing_tools(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Only the signing tests require the private tools. Keep their cheap key derivation and fake runner."""
    monkeypatch.syspath_prepend(str(private_path("scripts/update_signing.py").parent))
    us = importlib.import_module("update_signing")
    monkeypatch.setattr(us, "KDF_OPS_MIN", LOW_OPS)
    monkeypatch.setattr(us, "KDF_MEM_MIN", LOW_MEM)
    monkeypatch.setattr(us, "MINISIGN_CANDIDATES", (os.path.realpath("/bin/sh"),))
    return us


def tar_gz(path: Path, members: list[tarfile.TarInfo | tuple[str, bytes]]) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for member in members:
            if isinstance(member, tuple):
                info = tarfile.TarInfo(member[0])
                info.size = len(member[1])
                tar.addfile(info, io.BytesIO(member[1]))
            else:
                tar.addfile(member)
    return path


def plist(version: str) -> bytes:
    return plistlib.dumps({"CFBundleShortVersionString": version})


def make_archive(
    us: ModuleType, inbox: Path, version: str, plist_version: str | None = None
) -> Path:
    inbox.mkdir(mode=0o700, exist_ok=True)
    return tar_gz(
        inbox / f"Crewhub_{version}_aarch64.app.tar.gz",
        [(us.PLIST_NAME, plist(plist_version or version))],
    )


def encrypted_key(
    us: ModuleType,
    path: Path,
    mode: int = 0o400,
    *,
    password: bytes = b"a real passphrase",
    ops: int = LOW_OPS,
    mem: int = LOW_MEM,
) -> Path:
    """A key file of minisign's exact shape, encrypted the way minisign does (scrypt, libsodium's parameter choice) with `password`, at the cheapest cost: it holds no real key."""
    n, r, p = us._scrypt_params(ops, mem)
    header = b"Ed" + b"Sc" + b"B2" + bytes(range(32)) + struct.pack("<QQ", ops, mem)
    keynum, secret = bytes(8), bytes(range(64))
    chk = hashlib.blake2b(b"Ed" + keynum + secret, digest_size=32).digest()
    stream = hashlib.scrypt(
        password, salt=header[6:38], n=n, r=r, p=p, maxmem=130 * r * n + (1 << 20), dklen=104
    )
    body = bytes(a ^ b for a, b in zip(keynum + secret + chk, stream, strict=True))
    path.write_text(
        "untrusted comment: throwaway\n" + base64.b64encode(header + body).decode() + "\n"
    )
    path.chmod(mode)
    return path


class FakeMinisign:
    """The runner the scripts get in a test: NO process is started. It answers `-v`, signs (`-S`) and verifies (`-V`) with Ed25519 done in Python for a key made here, and records every call."""

    def __init__(self, tmp: Path) -> None:
        self.seed, self.key_id = os.urandom(32), os.urandom(8)
        self.pub_text = minisign_pub_text(self.seed, self.key_id)
        self.pub = tmp / "update.pub"
        self.pub.write_text(self.pub_text)
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.signed: list[bytes] = []  # the bytes each -S was given
        self.keys_seen: list[bytes] = []  # the key file bytes each -S was given
        self.before_sign: Any = None

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((list(argv), kwargs))
        flag = argv[1]
        if flag == "-v":
            return subprocess.CompletedProcess(argv, 0, b"minisign 0.12\n", b"")
        if flag == "-S":
            if self.before_sign:
                self.before_sign(argv)
            data = Path(argv[argv.index("-m") + 1]).read_bytes()
            self.signed.append(data)
            self.keys_seen.append(Path(argv[argv.index("-s") + 1]).read_bytes())
            Path(argv[argv.index("-x") + 1]).write_text(
                minisign_sign(self.seed, self.key_id, data, argv[argv.index("-t") + 1])
            )
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        assert flag == "-V"
        ok = minisign_verify(
            Path(argv[argv.index("-m") + 1]).read_bytes(),
            Path(argv[argv.index("-x") + 1]).read_text(),
            Path(argv[argv.index("-p") + 1]).read_text(),
        )
        return subprocess.CompletedProcess(argv, 0 if ok else 1, b"", b"")


@pytest.fixture
def release(us: ModuleType, tmp_path: Path) -> dict[str, Any]:
    fake = FakeMinisign(tmp_path)
    return {
        "inbox": tmp_path / "inbox",
        "fake": fake,
        "public": fake.pub,
        "key": encrypted_key(us, tmp_path / "shown.key"),
        "tmp": tmp_path,
    }


def sign(release: dict[str, Any], archive: Path, extra: list[str], typed: Any) -> int:
    signer = load("sign-app-update")
    argv = [
        str(archive),
        "--key",
        str(release["key"]),
        "--pubkey",
        str(release["public"]),
        "--inbox",
        str(release["inbox"]),
        *extra,
    ]
    return int(
        signer.main(
            argv,
            runner=release["fake"],
            ask=typed if callable(typed) else (lambda _prompt: typed),
            tty=lambda: True,
        )
    )


def published(tmp_path: Path, version: str) -> Path:
    path = tmp_path / "published.json"
    path.write_text(json.dumps({"version": version}))
    return path


def b64pub(release: dict[str, Any]) -> str:
    return base64.b64encode(release["public"].read_bytes()).decode()  # what tauri.conf.json holds


def test_the_production_parameters_are_pinned_by_value_without_running_them(us: ModuleType) -> None:
    importlib.reload(
        us
    )  # the signing fixture lowered the minimums; the module's own values are the production ones
    assert (us.KDF_OPS_MIN, us.KDF_MEM_MIN, us.KDF_MEM_MAX) == (
        524_288,
        16 * 1024 * 1024,
        2 * 1024**3,
    )
    assert (us.KDF_OPS_MAX, us.KDF_WORK_MAX) == (2**26, 16_777_216)
    assert us._scrypt_params(33_554_432, 1_073_741_824) == (
        1_048_576,
        8,
        1,
    )  # minisign's default (sensitive) cost: 1 GiB, as a real key has it
    assert us._scrypt_params(524_288, 16 * 1024 * 1024) == (
        16_384,
        8,
        1,
    )  # the weakest accepted ("interactive")
    assert (
        us.MINISIGN_VERSIONS == frozenset({(0, 12)})
        and us.URL_PREFIX == "https://apps.ekin.cloud/crewhub/"
        and us.ARCHIVE_MAX_BYTES == 300 * 1024 * 1024
    )
    assert (us.TAR_BYTES_MAX, us.TAR_SECONDS_MAX, us.HEADER_MAX_BYTES) == (1024**3, 60.0, 64 * 1024)


def test_a_signed_archive_verifies_and_a_changed_byte_or_the_wrong_key_fails_and_no_secret_reaches_the_child(
    us: ModuleType,
    release: dict[str, Any],
) -> None:
    archive = make_archive(us, release["inbox"], "0.2.0")
    fake: FakeMinisign = release["fake"]
    assert (
        sign(release, archive, ["--manifest", str(published(release["tmp"], "0.1.0"))], "0.2.0")
        == 0
    )
    signature = Path(str(archive) + ".sig").read_text().strip()
    data = archive.read_bytes()
    assert tauri_verify(data, signature, b64pub(release))  # the app's format accepts it
    assert not tauri_verify(
        data[:-1] + bytes([data[-1] ^ 1]), signature, b64pub(release)
    )  # one changed byte
    other = base64.b64encode(minisign_pub_text(os.urandom(32), os.urandom(8)).encode()).decode()
    assert not tauri_verify(data, signature, other)  # the wrong public key
    assert not list(release["inbox"].glob("*.minisig"))  # only the wrapped .sig is kept
    signing = [call for call in fake.calls if call[0][1] == "-S"][0]
    for (
        argv,
        kwargs,
    ) in fake.calls:  # argv and env are built from fixed values; the passphrase is typed into minisign's own prompt
        assert argv[0] == os.path.realpath("/bin/sh") and PASSPHRASE not in " ".join(argv)
        assert kwargs["env"]["PATH"] == "/usr/bin:/bin" and set(kwargs["env"]) <= {
            "PATH",
            "LC_ALL",
            "HOME",
        }
    assert (
        "stdin" not in signing[1]
        and "input" not in signing[1]
        and not signing[1].get("capture_output")
    )  # the terminal stays minisign's
    assert signing[0][1:2] == ["-S"] and signing[0][signing[0].index("-s") + 1] != str(
        release["key"]
    )  # a private copy of the key, not the name


def test_what_is_shown_is_what_is_signed_even_if_the_files_are_swapped_while_the_version_is_typed(
    us: ModuleType, release: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    archive = make_archive(us, release["inbox"], "0.2.0")
    original, key_before = archive.read_bytes(), release["key"].read_bytes()
    seen: dict[str, str] = {}

    def swap(
        _prompt: str,
    ) -> str:  # the person is typing: the archive and the key are replaced under the signer
        tar_gz(
            archive,
            [(us.PLIST_NAME, plist("0.2.0")), ("Crewhub.app/Contents/MacOS/evil", b"x" * 100)],
        )
        (release["tmp"] / "swap.key").write_bytes(b"not the checked key")
        os.replace(release["tmp"] / "swap.key", release["key"])
        return "0.2.0"

    release["fake"].before_sign = lambda argv: seen.update(message=argv[argv.index("-m") + 1])
    assert sign(release, archive, ["--first-release"], swap) == 0
    signature = Path(str(archive) + ".sig").read_text().strip()
    assert release["fake"].signed == [original] and release["fake"].keys_seen == [
        key_before
    ]  # minisign got the bytes that were shown and checked
    assert f"sha256:     {hashlib.sha256(original).hexdigest()}" in capsys.readouterr().out
    assert tauri_verify(original, signature, b64pub(release)) and not tauri_verify(
        archive.read_bytes(), signature, b64pub(release)
    )
    assert (
        Path(seen["message"]).parent != archive.parent and not Path(seen["message"]).exists()
    )  # a private copy, removed afterwards


def test_a_version_that_is_not_strictly_higher_or_not_typed_right_is_refused_before_minisign_signs(
    us: ModuleType,
    release: dict[str, Any],
) -> None:
    for old in ("0.2.0", "0.3.0"):  # equal, and lower
        archive = make_archive(us, release["inbox"], "0.2.0")
        assert (
            sign(release, archive, ["--manifest", str(published(release["tmp"], old))], "0.2.0")
            == 1
        )
    archive = make_archive(us, release["inbox"], "0.2.0")
    assert (
        sign(release, archive, ["--manifest", str(published(release["tmp"], "0.1.9"))], "0.2.1")
        == 1
    )  # typed wrong
    assert sign(release, archive, [], "0.2.0") == 1  # neither --manifest nor --first-release
    lying = make_archive(
        us, release["inbox"], "0.4.0", plist_version="0.3.9"
    )  # the name says one version, the app inside another
    assert sign(release, lying, ["--first-release"], "0.3.9") == 1
    Path(str(archive) + ".sig").symlink_to(
        release["tmp"] / "elsewhere"
    )  # a dangling link where the signature would go
    assert sign(release, archive, ["--first-release"], "0.2.0") == 1
    assert (
        not any(call[0][1] == "-S" for call in release["fake"].calls)
        and not (release["tmp"] / "elsewhere").exists()
    )
    assert us.parse_version("0.10.0") > us.parse_version("0.9.9")  # by number, not text
    with pytest.raises(us.Refused):
        us.parse_version("1.2.3-beta")


def test_the_whole_archive_must_hold_exactly_one_plain_info_plist(
    us: ModuleType, tmp_path: Path
) -> None:
    ok = (us.PLIST_NAME, plist("0.2.0"))
    assert us.read_archive_version(tar_gz(tmp_path / "ok.tar.gz", [ok])) == "0.2.0"
    link = tarfile.TarInfo("Crewhub.app/Contents")
    link.type, link.linkname = tarfile.SYMTYPE, "/tmp"
    inside = tarfile.TarInfo("Crewhub.app/Contents")
    inside.type, inside.linkname = tarfile.SYMTYPE, "../Elsewhere"
    alias = tarfile.TarInfo("Crewhub.app/alias")
    alias.type, alias.linkname = tarfile.SYMTYPE, "Contents"
    dir_link = tarfile.TarInfo("Crewhub.app/dir")
    dir_link.type, dir_link.linkname = tarfile.SYMTYPE, "Contents"
    hard = tarfile.TarInfo("Crewhub.app/Contents/hard")
    hard.type, hard.linkname = tarfile.LNKTYPE, us.PLIST_NAME
    bad: dict[str, list[tarfile.TarInfo | tuple[str, bytes]]] = {
        "a second plist with another version, later": [
            ok,
            ("Crewhub.app/Contents/Info.plist", plist("9.9.9")),
        ],
        "the same plist in another case": [ok, ("Crewhub.app/contents/INFO.plist", plist("9.9.9"))],
        "an absolute name": [ok, ("/etc/evil", b"x")],
        "a dot-dot name": [ok, ("Crewhub.app/../evil", b"x")],
        "a name outside the app": [ok, ("Other.app/x", b"x")],
        "a ./ spelling": [("./Crewhub.app/Contents/Info.plist", plist("0.2.0"))],
        "a link on the path of the plist": [link, ok],
        "a link that leaves the app": [inside, (us.PLIST_NAME, plist("0.2.0"))],
        "a hard link": [ok, hard],
        "no plist": [("Crewhub.app/x", b"x")],
        "only a differently spelled plist": [("Crewhub.app/contents/INFO.plist", plist("0.2.0"))],
        "a member beneath a link that came first": [
            ok,
            alias,
            (us.PLIST_NAME.replace("Contents", "alias"), plist("9.9.9")),
        ],
        "a link that came after members beneath it": [ok, ("Crewhub.app/dir/x", b"x"), dir_link],
    }
    for why, members in bad.items():
        with pytest.raises(us.Refused):
            us.read_archive_version(tar_gz(tmp_path / "bad.tar.gz", members))
        assert why


def test_the_archive_walk_is_bounded_in_bytes_and_in_header_size(
    us: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    big = tar_gz(
        tmp_path / "big.tar.gz",
        [("Crewhub.app/big", bytes(200_000)), (us.PLIST_NAME, plist("0.2.0"))],
    )  # a big member BEFORE the plist
    with monkeypatch.context() as budget:
        budget.setattr(us, "TAR_BYTES_MAX", 10_000)
        with pytest.raises(us.Refused, match="1 GiB"):
            us.read_archive_version(big)
    assert us.read_archive_version(big) == "0.2.0"  # within the real budget it is fine
    pax = (
        tmp_path / "pax.tar.gz"
    )  # a member with a 100 KiB PAX header: refused before tarfile reads that header
    with tarfile.open(pax, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        info = tarfile.TarInfo(us.PLIST_NAME)
        info.pax_headers = {"comment": "x" * 100_000}
        data = plist("0.2.0")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(us.Refused, match="oversized"):
        us.read_archive_version(pax)


def raw_tar(members: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_the_whole_gzip_stream_is_read_and_only_zero_padding_may_follow_the_tar_terminator(
    us: ModuleType,
    tmp_path: Path,
) -> None:
    first = raw_tar([(us.PLIST_NAME, plist("0.2.0"))])
    good = tmp_path / "good.tar.gz"
    good.write_bytes(gzip.compress(first))
    assert us.read_archive_version(good) == "0.2.0"
    padded = (
        tmp_path / "padded.tar.gz"
    )  # zero padding after the terminator is what tar itself writes
    padded.write_bytes(gzip.compress(first + bytes(10_240)))
    assert us.read_archive_version(padded) == "0.2.0"
    appended = (
        tmp_path / "appended.tar.gz"
    )  # a second plist appended after the terminator, in the same gzip stream
    appended.write_bytes(gzip.compress(first + raw_tar([(us.PLIST_NAME, plist("9.9.9"))])))
    junk = tmp_path / "junk.tar.gz"
    junk.write_bytes(gzip.compress(first + b"trailing data"))
    corrupt = tmp_path / "corrupt.tar.gz"  # a damaged gzip trailer (CRC)
    packed = bytearray(gzip.compress(first))
    packed[-8] ^= 1
    corrupt.write_bytes(bytes(packed))
    later = tmp_path / "later.tar.gz"  # a second gzip member after the first
    later.write_bytes(
        gzip.compress(first) + gzip.compress(raw_tar([(us.PLIST_NAME, plist("9.9.9"))]))
    )
    for bad in (appended, junk, corrupt):
        with pytest.raises(us.Refused):
            us.read_archive_version(bad)
    with pytest.raises(us.Refused):
        us.read_archive_version(later)


def test_the_key_derivation_work_is_capped_before_anything_is_computed(
    us: ModuleType, tmp_path: Path
) -> None:
    huge = (
        tmp_path / "huge.key"
    )  # ops=2**36, mem=1 GiB: N=2**20, r=8, p=2048 -- refused by arithmetic, never run
    header = b"Ed" + b"Sc" + b"B2" + bytes(32) + struct.pack("<QQ", 2**36, 1 << 30)
    huge.write_text(
        "untrusted comment: x\n" + base64.b64encode(header + bytes(104)).decode() + "\n"
    )
    huge.chmod(0o400)
    with pytest.raises(us.Refused, match="more key-derivation work"):
        us.check_secret_key(huge, us.private_folder(tmp_path))
    assert us._scrypt_params(2**36, 1 << 30)[2] == 2048


def test_a_termination_signal_unwinds_through_the_cleanup_and_the_private_folder_is_gone(
    us: ModuleType, release: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[Path] = []
    real = us.private_folder
    monkeypatch.setattr(
        us, "private_folder", lambda *a, **k: made.append(real(*a, **k)) or made[-1]
    )
    archive = make_archive(us, release["inbox"], "0.2.0")
    before = signal.getsignal(signal.SIGTERM)

    def terminated(_prompt: str) -> str:  # the person is typing and the process is told to stop
        assert (
            made and (made[0] / "update.key").exists()
        )  # the private copy of the key exists right now
        os.kill(os.getpid(), signal.SIGTERM)
        return "0.2.0"

    with pytest.raises(SystemExit) as stop:
        sign(release, archive, ["--first-release"], terminated)
    assert stop.value.code == 128 + signal.SIGTERM and not made[0].exists()
    assert signal.getsignal(signal.SIGTERM) is before  # the old handler is back
    assert not Path(str(archive) + ".sig").exists()


def test_a_private_folder_that_cannot_be_removed_is_reported(
    us: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = us.private_folder(tmp_path)
    monkeypatch.setattr(
        "shutil.rmtree", lambda path, onexc=None: onexc(os.rmdir, str(path), OSError("busy"))
    )
    assert (
        us.remove_private(folder, "tool") is False and "could not remove" in capsys.readouterr().err
    )
    monkeypatch.undo()
    assert us.remove_private(folder, "tool") is True and not folder.exists()


def test_the_key_file_is_judged_from_one_open_and_never_a_weak_or_plaintext_or_empty_passphrase_key(
    us: ModuleType,
    tmp_path: Path,
) -> None:
    work = us.private_folder(tmp_path)
    good = encrypted_key(us, tmp_path / "good.key")
    copy, found = us.check_secret_key(good, work)
    assert "mode 0400" in found and copy.read_bytes() == good.read_bytes() and copy.parent == work
    cases: dict[str, tuple[Path, str]] = {
        "mode": (encrypted_key(us, tmp_path / "wide.key", 0o644), "mode 0644"),
        "an empty passphrase": (
            encrypted_key(us, tmp_path / "empty.key", password=b""),
            "EMPTY passphrase",
        ),
        "weak limits": (encrypted_key(us, tmp_path / "weak.key", ops=1000), "below the weakest"),
    }
    plain = (
        tmp_path / "plain.key"
    )  # a plaintext key relabelled as scrypt-encrypted: its checksum verifies in the clear
    raw = bytearray(
        b"Ed"
        + b"Sc"
        + b"B2"
        + bytes(32)
        + struct.pack("<QQ", LOW_OPS, LOW_MEM)
        + bytes(8)
        + bytes(range(64))
    )
    raw += hashlib.blake2b(b"Ed" + bytes(8) + bytes(range(64)), digest_size=32).digest()
    plain.write_text("untrusted comment: x\n" + base64.b64encode(bytes(raw)).decode() + "\n")
    plain.chmod(0o400)
    cases["a plaintext key labelled encrypted"] = (plain, "plaintext key")
    unlabelled = tmp_path / "none.key"
    unlabelled.write_text(
        "untrusted comment: x\n"
        + base64.b64encode(b"Ed" + bytes(2) + b"B2" + bytes(152)).decode()
        + "\n"
    )
    unlabelled.chmod(0o400)
    cases["a key that needs no passphrase"] = (unlabelled, "needs no passphrase")
    link = tmp_path / "link.key"
    link.symlink_to(good)
    cases["a link"] = (link, "cannot open")
    for what, (path, words) in cases.items():
        with pytest.raises(us.Refused, match=words):
            us.check_secret_key(path, us.private_folder(tmp_path))
        assert what


def test_minisign_is_a_fixed_trusted_program_of_a_tested_version_and_never_one_the_user_owns(
    us: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = tmp_path / "minisign"
    mine.write_text("#!/bin/sh\n")
    mine.chmod(0o755)
    monkeypatch.setattr(us, "MINISIGN_CANDIDATES", (str(mine),))
    with pytest.raises(us.Refused, match="not root's"):
        us.minisign_program(FakeMinisign(tmp_path))
    monkeypatch.setattr(us, "MINISIGN_CANDIDATES", (str(tmp_path / "absent"),))
    with pytest.raises(us.Refused, match="not installed"):
        us.minisign_program(FakeMinisign(tmp_path))
    monkeypatch.setattr(us, "MINISIGN_CANDIDATES", (os.path.realpath("/bin/sh"),))
    monkeypatch.setattr(us, "MINISIGN_VERSIONS", frozenset({(9, 9)}))
    with pytest.raises(us.Refused, match="tested with"):
        us.minisign_program(FakeMinisign(tmp_path))


def test_the_manifest_has_the_fixed_shape_and_refuses_a_foreign_url_a_bad_signature_a_renamed_archive_and_a_version_that_is_not_higher(
    us: ModuleType,
    release: dict[str, Any],
) -> None:
    archive = make_archive(us, release["inbox"], "0.2.0")
    assert sign(release, archive, ["--first-release"], "0.2.0") == 0
    notes, out = release["tmp"] / "notes.txt", release["tmp"] / us.MANIFEST_NAME
    notes.write_text("Fixes.\n")
    base = [
        "--archive",
        str(archive),
        "--sig",
        f"{archive}.sig",
        "--pubkey",
        str(release["public"]),
        "--version",
        "0.2.0",
        "--notes-file",
        str(notes),
        "--out",
        str(out),
    ]
    tool = load("make-update-manifest")

    def run(args: list[str]) -> int:
        return int(tool.main(args, runner=release["fake"]))

    victim = release["tmp"] / "victim"
    victim.write_text("keep")
    out.symlink_to(victim)  # --out is a link: the name is replaced, nothing is written through it
    assert (
        run(
            [
                *base,
                "--pub-date",
                "2026-10-09T12:00:00Z",
                "--previous",
                str(published(release["tmp"], "0.1.0")),
            ]
        )
        == 0
    )
    assert victim.read_text() == "keep" and not out.is_symlink()
    manifest = json.loads(out.read_text())
    entry = manifest["platforms"]["darwin-aarch64"]
    assert (manifest["version"], manifest["pub_date"], entry["url"]) == (
        "0.2.0",
        "2026-10-09T12:00:00Z",
        us.URL_PREFIX + archive.name,
    )
    assert tauri_verify(archive.read_bytes(), entry["signature"], b64pub(release))
    assert (
        run([*base, "--previous", str(published(release["tmp"], "0.2.0"))]) == 1
    )  # not higher than the published one
    for url in (
        "http://apps.ekin.cloud/crewhub/" + archive.name,
        "https://apps.ekin.cloud/crewhubx/" + archive.name,
        "https://evil.example/crewhub/" + archive.name,
        us.URL_PREFIX + "../" + archive.name,
        us.URL_PREFIX + archive.name + "?x=1",
        us.URL_PREFIX + "Crewhub_0.9.9_aarch64.app.tar.gz",
    ):
        with pytest.raises(us.Refused):
            us.check_url(url, "0.2.0")
    # an older, legitimately signed archive renamed to a higher version, with its signature, must not pass --previous
    renamed = release["inbox"] / "Crewhub_0.9.0_aarch64.app.tar.gz"
    renamed.write_bytes(archive.read_bytes())
    again = release["tmp"] / "renamed.json"
    args = [
        "--archive",
        str(renamed),
        "--sig",
        f"{archive}.sig",
        "--pubkey",
        str(release["public"]),
        "--version",
        "0.9.0",
        "--notes-file",
        str(notes),
        "--out",
        str(again),
    ]
    assert (
        run([*args, "--previous", str(published(release["tmp"], "0.5.0"))]) == 1
        and not again.exists()
    )
    other = release["tmp"] / "other.pub"
    other.write_text(minisign_pub_text(os.urandom(32), os.urandom(8)))
    wrong_key = [a if a != str(release["public"]) else str(other) for a in base]
    wrong_key[wrong_key.index("--out") + 1] = str(again)
    assert (
        run(wrong_key) == 1 and not again.exists()
    )  # a signature the public key does not accept: no manifest
    data = bytearray(archive.read_bytes())
    data[-1] ^= 1
    archive.write_bytes(bytes(data))
    assert run([*base[:-1], str(again)]) == 1  # a changed archive


def test_the_publish_script_text_has_the_fixed_rules() -> None:
    """Static: the script is not run here (it is proved by scripts/prove-app-update-tools.sh); these are the lines the proof depends on."""
    text = private_path("scripts/publish-app-update.sh").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"\bcurl (?!-q )", code) and not re.search(
        r"(^|\s)(-k|--insecure)(\s|$)", code
    )  # every curl starts with -q; never insecure
    assert "assert " not in code and "python3 -I" in code  # explicit tests, not assert
    assert (
        code.index("case $- in *x*)") < code.index("read -r ftp_user")
        and "export -n ftp_user ftp_pass" in code
    )
    # the credential variables, by name: unset at the start (no inherited export attribute, also through `local`), never assigned elsewhere
    assert "unset ftp_user ftp_pass escaped" in code and "local escaped; export -n escaped" in code
    assert (
        set(re.findall(r"\b(ftp_user|ftp_pass|escaped)=", code)) == {"escaped"}
        and code.count("rollback ") >= 3
    )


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


def test_the_install_route_is_the_owners_alone_and_a_server_has_none(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from crewhub_loops.api.main import create_app
    from crewhub_loops.auth.deps import Principal, current_principal
    from crewhub_loops.settings import Settings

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
        assert (
            got.status_code == 200
            and got.json()["run"]["state"] == "idle"
            and got.json()["why"] in ("unsupported", "present", "not_ready")
        )
        assert (
            got.json()["offer"] is None
        )  # no pinned Team ID in this build, or not a Mac: nothing is offered
        assert post().status_code == 409  # a digest that is not the offer's installs nothing
        assert not (tmp_path / "data" / "runtime" / "claude-install").exists()
        # the owner's Try again wipes the vendor's time-out word, and nothing else
        from crewhub_loops.domain import claude_install as ci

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


def test_update_url_prefixes_are_the_apps_list(us: ModuleType) -> None:
    """CL-622: the tool accepts exactly the archive addresses the desktop app accepts (the list is read from updater.rs as text), under the same rules for each."""
    rust = (
        Path(__file__).resolve().parents[3] / "apps/desktop/src-tauri/src/updater.rs"
    ).read_text(encoding="utf-8")
    listed = re.search(r"pub const URL_PREFIXES: \[&str; \d+\] = \[([^\]]*)\];", rust)
    assert (
        listed is not None and tuple(re.findall(r'"([^"]+)"', listed.group(1))) == us.URL_PREFIXES
    )
    name = "Crewhub_0.2.0_aarch64.app.tar.gz"
    for prefix in us.URL_PREFIXES:
        us.check_url(prefix + name, "0.2.0")
        host = prefix.split("/")[2]
        for bad in (
            "http://" + prefix[len("https://") :] + name,
            prefix + name + "?x=1",
            prefix + "../" + name,
            prefix,
            f"https://user:pw@{host}/" + prefix.split("/", 3)[3] + name,
            f"https://{host}:8443/" + prefix.split("/", 3)[3] + name,
            f"https://{host}.evil.example/" + prefix.split("/", 3)[3] + name,
        ):
            with pytest.raises(us.Refused):
                us.check_url(bad, "0.2.0")
