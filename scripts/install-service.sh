#!/bin/sh
# POSIX entry point: use this file's immutable commit URL, then pipe to sh.
# The source installer owns provisioning and its path safety checks.
main() {
    set -eu
    umask 077
    if [ "${1:-}" = --help ] && [ "$#" -eq 1 ]; then
        printf '%s\n' 'Install CrewHub as a macOS login service.' \
            'Usage: sh install-service.sh [--dir PATH] [--owner ID] [--port PORT]' \
            'Development overrides require CREWHUB_COMMIT (full SHA) and CREWHUB_INSTALLER_SHA256.' \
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
    default_commit='bd37398f0d941e36d0f6dcf1447be9b3f40c727d'
    default_installer_sha256='720c0d7caaca99186e664a844bf7204757d6eb78c44319bcc6763d8fd30f5b3e'
    commit=${CREWHUB_COMMIT:-$default_commit}
    installer_sha256=${CREWHUB_INSTALLER_SHA256:-$default_installer_sha256}
    # In some macOS locales the shell range a-f also matches uppercase letters.
    case "$commit" in ''|*[!0123456789abcdef]*) echo 'crewhub: a full lowercase commit SHA is required' >&2; exit 1 ;; esac
    [ "${#commit}" -eq 40 ] || { echo 'crewhub: a full 40-character commit SHA is required' >&2; exit 1; }
    case "$installer_sha256" in ''|*[!0123456789abcdef]*) echo 'crewhub: the pinned installer SHA-256 is required' >&2; exit 1 ;; esac
    [ "${#installer_sha256}" -eq 64 ] || { echo 'crewhub: the pinned installer SHA-256 must have 64 characters' >&2; exit 1; }
    [ "$(uname -s)" = Darwin ] || { echo 'crewhub: service install currently supports macOS only' >&2; exit 1; }
    command -v curl >/dev/null 2>&1 || { echo 'crewhub: curl is required' >&2; exit 1; }
    command -v sha256sum >/dev/null 2>&1 || command -v shasum >/dev/null 2>&1 || { echo 'crewhub: sha256sum or shasum is required' >&2; exit 1; }
    work=$(mktemp -d "${TMPDIR:-/tmp}/crewhub-install.XXXXXXXX")
    trap 'rm -rf "$work"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM HUP
    # raw.githubusercontent.com serves this immutable URL directly; do not follow redirects.
    status=$(curl -q -fsS --proto '=https' --tlsv1.2 \
        --retry 3 --connect-timeout 10 --max-time 120 \
        "https://raw.githubusercontent.com/EKINSOL-DEV/crewhub/$commit/scripts/install-source.sh" \
        --write-out '%{http_code}' -o "$work/install-source.sh")
    [ "$status" = 200 ] || { echo 'crewhub: installer download did not return HTTP 200' >&2; exit 1; }
    (
        cd "$work"
        printf '%s  %s\n' "$installer_sha256" install-source.sh > selected.sha256
        if command -v sha256sum >/dev/null 2>&1; then
            sha256sum -c selected.sha256
        else
            shasum -a 256 -c selected.sha256
        fi
    )
    /bin/bash "$work/install-source.sh" --commit "$commit" --service "$@"
}

# No shell command runs until the complete function has been received.
main "$@"
