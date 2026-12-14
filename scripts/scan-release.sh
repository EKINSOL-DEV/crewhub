#!/bin/sh
# The release scan (CL-491 road 1), run by the deploy lead on the host that holds the private word list, on the very tarball that will
# be published, after it is signed and before the coordinator's GO. Everything happens in ONE python process (scripts/scan_release.py:
# its docstring says what it checks, prints and leaves behind if it is killed); the GO quotes its last line:
#   release scan: crewhub-loops-<tag>.tar.gz commit <40 hex> sha256 <64 hex> signature verified: <F> files searched, 0 finds
#
#   scripts/scan-release.sh <folder>/crewhub-loops-<tag>.tar.gz      (SHA256SUMS and SHA256SUMS.minisig beside it)
exec python3 -I -B "$(dirname "$0")/scan_release.py" "$@"
