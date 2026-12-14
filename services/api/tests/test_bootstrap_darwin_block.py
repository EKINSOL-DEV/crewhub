"""CL-536 (the line on a stock Mac): every difference for macOS in `scripts/bootstrap.sh` sits in marked blocks. Without them the script is the pinned text below (pure text, no process); a change to the non-Mac text is a change of this pin, made on purpose."""

import hashlib
import re

from public_copy import private_path

BEFORE_SHA256 = "213b4af8bd59efa7a06fd8efe9dbc954dc13d7c85924f87274e7f378050d4d33"  # scripts/bootstrap.sh without its Darwin blocks (CL-763: the closing line only for exit 6, and it only points up; before: 267164e6..., 8436e8d4..., b9b38e94...; CL-672, outside review round 1 on #1441: a fallback helper that does not parse is one sentence; before: d9efd2e7...; CL-672, the raw-names follow-up: every refusal that prints tarball text goes through shown, which moves up next to no(); before: 69bced93...; CL-672, outside review round 1 on #1433: a refused name shows no character that is not printable; before: 52c88199...; CL-672: the member-name rule last, and an extraction error is one sentence; before: 6f29f9af...; CL-672 step 1, outside review round 1: the file under any spelling, RecursionError; before: 8345561a...; CL-672 step 1: the member lists read from scripts/release-members.json; before: 137cdff0...; CL-536: the roomier output and the banner; before: b0e896d4...; CL-536: every python probe isolated and bounded; the script of #1086 had 54bbc626...). The PUBKEY value is NOT part of the pin (it is the release key, guarded by scripts/check_release_key.py; the old key's text hashed to 497f2016... before the rotation of 27/10)


def test_without_the_darwin_blocks_bootstrap_is_the_pinned_script() -> None:
    data = private_path("scripts/bootstrap.sh").read_bytes()
    assert data.count(b"# BEGIN DARWIN") == 2 and data.count(b"# END DARWIN") == 2
    left = re.sub(rb"[ \t]*# BEGIN DARWIN.*?# END DARWIN\n\n?", b"", data, flags=re.S)
    left = re.sub(
        rb'(?m)^PUBKEY="[^"]*"', b'PUBKEY="<release key>"', left
    )  # a key rotation is not a change of the script
    assert hashlib.sha256(left).hexdigest() == BEFORE_SHA256
