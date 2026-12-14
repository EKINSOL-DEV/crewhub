"""CL-536 slice 6: the real key files (`service_keys`), on a throwaway folder: 0400, never replaced, the digest is that of the written bytes, a link in the way is
refused. (The rounds of `service_provision` are tested with a fake folder in `test_service_provision.py`.)"""

import hashlib
import os
import stat
from pathlib import Path

import pytest

from crewhub_loops import service_keys as sk


def test_a_key_is_made_once_sealed_and_never_replaced(tmp_path: Path) -> None:
    secrets_dir = tmp_path / "xc" / "secrets"
    store = sk.DirKeystore(secrets_dir)
    try:
        assert stat.S_IMODE(secrets_dir.stat().st_mode) == 0o700
        digest, inode = store.make_key("agent", "postman")
        path = secrets_dir / "agent-postman.key"
        raw = path.read_bytes()
        assert raw.startswith(b"chl_") and len(raw) == 47
        assert digest == hashlib.sha256(raw).hexdigest() and path.stat().st_ino == inode
        assert (
            stat.S_IMODE(path.stat().st_mode) == 0o400
            and store.key_state("agent-postman.key") == "ok"
        )
        with pytest.raises(FileExistsError):
            store.make_key("agent", "postman")
        assert path.read_bytes() == raw, "the key that was there is untouched"
        assert store.make_key("host", "box")[0] and (
            secrets_dir / "host-box.key"
        ).read_bytes().startswith(b"chh_")
        assert store.remove_if_inode("agent-postman.key", inode + 1) == "other"
        assert (
            store.remove_if_inode("agent-postman.key", inode) == "removed"
            and store.key_state("agent-postman.key") == "absent"
        )
        assert not [n for n in os.listdir(secrets_dir) if n.startswith(".")], (
            "no temporary name is left"
        )
        (secrets_dir / "agent-x.key").write_bytes(b"x")
        (secrets_dir / "agent-x.key").chmod(0o644)
        assert store.key_state("agent-x.key") == "bad"
    finally:
        store.close()


def test_a_link_or_a_loose_folder_is_refused(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(tmp_path / "real")
    with pytest.raises(sk.KeyFileError):
        sk.open_secrets(tmp_path / "link" / "secrets")
    loose = tmp_path / "loose"
    loose.mkdir(mode=0o755)
    loose.chmod(0o755)
    with pytest.raises(sk.KeyFileError):
        sk.open_secrets(loose)
