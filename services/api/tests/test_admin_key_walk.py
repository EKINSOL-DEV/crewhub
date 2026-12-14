"""Prod bug of 6/10 (CL-235): `crewhub lead new` answered no_key although the admin key file was fine. The walk to the key
opened every directory O_RDONLY, and a directory on the way that may be searched but not read (on a host: the company folder under /etc,
0711) refused it. The walk now asks only for search; a symlink on the way is still refused. A real directory is needed for
a permission, so this test uses the test's own temporary folder; nothing else is touched."""

import importlib.util
import os
import stat
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _cli() -> ModuleType:
    path = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
    spec = importlib.util.spec_from_file_location("crewhub_cli_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_walk_to_a_key_needs_search_only_and_follows_no_link(tmp_path: Path) -> None:
    cli = _cli()
    keys = tmp_path / "acme" / "secrets"
    keys.mkdir(parents=True)
    (keys / "admin-x.key").write_text("k\n")
    os.chmod(keys / "admin-x.key", 0o400)
    os.chmod(
        tmp_path / "acme", 0o311
    )  # searchable, not readable: what 0711 root is to another user
    try:
        if os.access(
            tmp_path / "acme", os.R_OK
        ):  # root reads everything: the permission cannot be shown
            pytest.skip("runs as a user that may read any directory")
        directory = cli.walk_to_directory(keys)
        try:
            fd = os.open("admin-x.key", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
            try:
                assert stat.S_IMODE(os.fstat(fd).st_mode) == 0o400 and os.read(fd, 8) == b"k\n"
            finally:
                os.close(fd)
        finally:
            os.close(directory)
    finally:
        os.chmod(tmp_path / "acme", 0o700)
    (tmp_path / "link").symlink_to(tmp_path / "acme")
    with pytest.raises(OSError):
        cli.walk_to_directory(tmp_path / "link" / "secrets")
