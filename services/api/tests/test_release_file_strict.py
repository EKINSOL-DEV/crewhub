"""CL-656 (PR 3, a FIX): the `RELEASE` file of a signed tarball is read by the one strict parser (`service_release.parse_release`), as the staged release's is.
Before, `service_extract.extract_release` took the LAST of a repeated key and let a file that is not UTF-8 out as a raw error. In memory: a tarball held in bytes, `FakeFs`.
Each case below goes through BOTH roads with the SAME bytes: `extract_release` (the signed tarball, at update time) and `read_release_file` (the staged release's folder)."""

from pathlib import Path

import pytest
import service_extract
import service_release

from fake_service_fs import FakeFs
from test_bootstrap import TAG, release_tar

COMMIT = "a" * 40
MALFORMED = "RELEASE is malformed"
UNREADABLE = "the release has no readable RELEASE file"


def extract(release_text: bytes) -> tuple[str, str]:
    fs = FakeFs()
    tarball, dest = Path("/w/crewhub-loops-x.tar.gz"), Path("/r/new")
    fs.put(tarball, release_tar(extra={"RELEASE": release_text}))
    fs.mkdirs(dest)
    fs.sync_all()
    return service_extract.extract_release(fs, tarball, dest, TAG)


def staged(release_text: bytes, tmp_path: Path) -> tuple[str, str]:
    folder = tmp_path / TAG
    folder.mkdir()
    (folder / "RELEASE").write_bytes(release_text)
    return service_release.read_release_file(folder)


def test_a_good_release_file_is_read_by_both_roads(tmp_path: Path) -> None:
    text = f"version={TAG}\ncommit={COMMIT}\ndate=2026-11-11\n".encode()
    assert extract(text) == staged(text, tmp_path) == (TAG, COMMIT)


@pytest.mark.parametrize(
    ("text", "tarball_says", "staged_says"),
    [
        # a repeated key: the tarball's reader used to let the last one win; both roads now give the same sentence
        (f"version=v0.0.1\nversion={TAG}\ncommit={COMMIT}\n".encode(), MALFORMED, MALFORMED),
        (f"version={TAG}\ncommit={COMMIT}\ncommit={COMMIT}\n".encode(), MALFORMED, MALFORMED),
        # not UTF-8: the tarball's reader used to let a raw UnicodeDecodeError out. The two roads do NOT say the same sentence, and this pins both:
        # the staged folder's reader has always said it cannot read the file (it never got as far as the text); the tarball's says the text is malformed.
        (
            f"version={TAG}\ncommit={COMMIT}\ndate=\xff\xfe\n".encode("latin-1"),
            MALFORMED,
            UNREADABLE,
        ),
    ],
    ids=["version twice", "commit twice", "not UTF-8"],
)
def test_a_repeated_key_and_a_file_that_is_not_utf8_are_refused_by_both_roads(
    text: bytes, tarball_says: str, staged_says: str, tmp_path: Path
) -> None:
    with pytest.raises(service_extract.AssetsRefused) as from_tarball:
        extract(text)
    with pytest.raises(service_release.ReleaseRefused) as from_folder:
        staged(text, tmp_path)
    assert str(from_tarball.value) == tarball_says
    assert str(from_folder.value) == staged_says
