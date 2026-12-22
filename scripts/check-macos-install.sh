#!/bin/bash
# Run only on a trusted, reviewed public commit available in this checkout.
# Not every version of Bash stops at a failed [[ ... ]] line under set -e, so every step of
# a check has its own exit. Keep it that way inside check_install: it is called before ||,
# where set -e does nothing.
set -euo pipefail
umask 077

if [[ $# -lt 1 || $# -gt 2 || ! $1 =~ ^[0-9a-f]{40}$ ]] ||
   [[ $# -eq 2 && $2 != --service ]]; then
    echo "Usage: bash scripts/check-macos-install.sh FULL_COMMIT_SHA [--service]" >&2
    exit 2
fi
if [[ $(uname -s) != Darwin || $EUID -eq 0 ]]; then
    echo "Run as a logged-in macOS user." >&2
    exit 2
fi

sha=$1
here=$(dirname "$0") || exit 2
cd "$here/.." || exit 2
export GIT_NO_REPLACE_OBJECTS=1
kind=$(git cat-file -t "$sha") || exit 2
[[ $kind == commit ]] || exit 2
printf 'macOS %s %s commit %s\n' "$(sw_vers -productVersion)" "$(uname -m)" "$sha"

check_install() (
    mode=$1
    parent=$(mktemp -d /tmp/chl-ci.XXXXXXXX) || exit 1
    root=$parent/install
    # Keep a failed installation available for inspection. Never discard an
    # installation while its process or service ownership may be uncertain.
    trap 'echo "Check incomplete. Inspect the disposable directory locally: $parent" >&2' EXIT
    mkdir "$parent/home" "$parent/tmp" || exit 1
    clean() {
        env -i HOME="$parent/home" TMPDIR="$parent/tmp/" PATH=/usr/bin:/bin:/usr/sbin:/sbin \
            LC_ALL=en_US.UTF-8 GIT_TERMINAL_PROMPT=0 CI=true "$@"
    }
    port=$(clean /usr/bin/python3 -I -B -c 'import socket
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])') || exit 1
    git cat-file blob "$sha:scripts/install-source.sh" >"$parent/install.sh" || exit 1
    printf 'Checking %s installation\n' "$mode"
    clean /bin/bash "$parent/install.sh" --commit "$sha" --dir "$root" \
        --port "$port" --owner smoke-admin --no-start >"$parent/build.log" 2>&1 || exit 1
    actual=$(clean git -C "$root/source" rev-parse HEAD) || exit 1
    [[ $actual == "$sha" ]] || {
        echo "The installed source is not commit $sha." >&2; exit 1; }
    shift
    clean "$root/source/services/api/.venv/bin/python" \
        "$root/source/scripts/smoke_source_install.py" --root "$root" "$@" || exit 1
    [[ $parent == /tmp/chl-ci.???????? && -d $parent && ! -L $parent ]] || {
        echo "Not removing an unexpected directory: $parent" >&2; exit 1; }
    rm -rf -- "$parent" || exit 1
    trap - EXIT
    printf 'PASS: %s installation at %s\n' "$mode" "$sha"
)

check_install launcher || exit 1
if [[ ${2:-} == --service ]]; then
    check_install service --service || exit 1
fi
