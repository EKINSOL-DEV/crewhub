#!/bin/sh
# POSIX entry point: use this file's immutable commit URL, then pipe to sh.
# The source installer owns provisioning and its path safety checks.
# The download and its check have their own exits; they do not depend on how a version of
# the shell applies set -e to a ( ... ) block.
main() {
    set -eu
    umask 077
    if [ "${1:-}" = --help ] && [ "$#" -eq 1 ]; then
        printf '%s\n' 'Install CrewHub as a macOS login service.' \
            'Usage: sh install-service.sh [--dir PATH] [--owner ID] [--port PORT]' \
            'Development overrides: set both CREWHUB_COMMIT (full SHA) and CREWHUB_INSTALLER_SHA256, or neither.' \
            'The service starts now and at login. No sudo or shell-profile changes.'
        return
    fi
    validate_args() {
        while [ "$#" -gt 0 ]; do
            case "$1" in
                --dir|--owner|--port)
                    [ "$#" -ge 2 ] && [ -n "$2" ] || { echo "crewhub: $1 needs a value" >&2; exit 1; }
                    shift 2 ;;
                *) echo "crewhub: unsupported service installer option: $1" >&2; exit 1 ;;
            esac
        done
    }
    validate_args "$@"
    [ "${CREWHUB_REF+x}" != x ] || { echo 'crewhub: CREWHUB_REF is not accepted; use an immutable installer command' >&2; exit 1; }
    # Reviewed immutable source revision and its installer digest.
    default_commit='a50fd0cea5c51fa475c1ada91f0cd7312816fb56'
    default_installer_sha256='e67e2caedee789da649524c52090538651a85e9174944d683e3d19d555e92f67'
    # Both overrides or neither: never a reviewed default paired with an override.
    if [ "${CREWHUB_COMMIT+x}" = x ] || [ "${CREWHUB_INSTALLER_SHA256+x}" = x ]; then
        [ "${CREWHUB_COMMIT+x}" = x ] && [ "${CREWHUB_INSTALLER_SHA256+x}" = x ] || {
            echo 'crewhub: set both CREWHUB_COMMIT and CREWHUB_INSTALLER_SHA256, or neither' >&2; exit 1; }
        commit=$CREWHUB_COMMIT
        installer_sha256=$CREWHUB_INSTALLER_SHA256
    else
        commit=$default_commit
        installer_sha256=$default_installer_sha256
    fi
    # In some macOS locales the shell range a-f also matches uppercase letters.
    case "$commit" in ''|*[!0123456789abcdef]*) echo 'crewhub: a full lowercase commit SHA is required' >&2; exit 1 ;; esac
    [ "${#commit}" -eq 40 ] || { echo 'crewhub: a full 40-character commit SHA is required' >&2; exit 1; }
    case "$installer_sha256" in ''|*[!0123456789abcdef]*) echo 'crewhub: the pinned installer SHA-256 is required' >&2; exit 1 ;; esac
    [ "${#installer_sha256}" -eq 64 ] || { echo 'crewhub: the pinned installer SHA-256 must have 64 characters' >&2; exit 1; }
    [ "$(uname -s)" = Darwin ] || { echo 'crewhub: service install currently supports macOS only' >&2; exit 1; }
    command -v curl >/dev/null 2>&1 || { echo 'crewhub: curl is required' >&2; exit 1; }
    command -v sha256sum >/dev/null 2>&1 || command -v shasum >/dev/null 2>&1 || { echo 'crewhub: sha256sum or shasum is required' >&2; exit 1; }
    work=$(mktemp -d "${TMPDIR:-/tmp}/crewhub-install.XXXXXXXX") || {
        echo 'crewhub: cannot create a temporary folder' >&2; exit 1; }
    trap 'rm -rf "$work"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM HUP
    # raw.githubusercontent.com serves this immutable URL directly; do not follow redirects.
    status=$(curl -q -fsS --proto '=https' --tlsv1.2 \
        --retry 3 --connect-timeout 10 --max-time 120 \
        "https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/$commit/scripts/install-source.sh" \
        --write-out '%{http_code}' -o "$work/install-source.sh") || {
        echo 'crewhub: the installer could not be downloaded; nothing was run' >&2; exit 1; }
    [ "$status" = 200 ] || { echo 'crewhub: installer download did not return HTTP 200' >&2; exit 1; }
    # Compare the digest itself: an empty or failed answer is never the pinned value.
    if command -v sha256sum >/dev/null 2>&1; then
        actual_sha256=$(sha256sum < "$work/install-source.sh") || actual_sha256=
    else
        actual_sha256=$(shasum -a 256 < "$work/install-source.sh") || actual_sha256=
    fi
    [ "${actual_sha256%% *}" = "$installer_sha256" ] || {
        echo 'crewhub: the downloaded installer does not match its SHA-256; nothing was run' >&2; exit 1; }
    /bin/bash "$work/install-source.sh" --commit "$commit" --service "$@"
}

# No shell command runs until the complete function has been received.
main "$@"
