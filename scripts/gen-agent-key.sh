#!/usr/bin/env bash
# Keys are fsynced at 0600, sealed to 0400, then installed atomically.
# Usage: gen-agent-key.sh [--scope agent|admin|host] [--rotate] [--print-digest] [--dir-fd N] <name> [<secrets-path>]
# --scope host (CL-183): a HOST key (`chh_` + 43, file `host-<name>.key`) for a deploy host's folder report: enrol its digest with
# `crewhub-hosts enroll --label deploy-folders --local --digest-stdin` (docs/hosts.md). Operator only, on the owner's word.
# --print-digest (a lane create, CL-79b): also prints `gen-agent-key: digest <sha256 hex>`, the digest of the very inode this run
# wrote, taken from the open file descriptor before the rename; the caller never reads the key file back.
# --dir-fd N (the executor, the outside review #454 P2): the secrets directory is ALREADY open as the inherited descriptor N, which the caller judged: every operation is relative to it and the
# pathname is not opened again (a directory swapped in at the path meanwhile is not written into). <secrets-path> is then only the name printed.
set +x
set -euo pipefail
scope=agent
rotate=0
print_digest=0
dir_fd=
while [[ ${1:-} == --* ]]; do
  case $1 in
    --scope) scope=${2:-}; shift 2 ;;
    --rotate) rotate=1; shift ;;
    --print-digest) print_digest=1; shift ;;
    --dir-fd) dir_fd=${2:-}; shift 2 ;;
    *) echo "gen-agent-key: unknown option" >&2; exit 2 ;;
  esac
done
name=${1:-}
if [[ -n $dir_fd && ! $dir_fd =~ ^[0-9]{1,4}$ ]]; then echo "gen-agent-key: --dir-fd takes a descriptor number" >&2; exit 2; fi
if [[ ! $name =~ ^[a-z0-9][a-z0-9-]{0,63}$ ]] || [[ $scope != agent && $scope != admin && $scope != host ]] || (( $# > 2 )); then
  echo "usage: $0 [--scope agent|admin|host] [--rotate] [--print-digest] <name> [<secrets-path>]" >&2
  exit 2
fi
# CL-491 A2, PR 3a: without <secrets-path> and CHL_SECRETS_DIR, the default of every platform: ~/.config/crewhub-loops/secrets (the home from the password database)
named=1
[[ -n ${2:-} || -n ${CHL_SECRETS_DIR:-} ]] || named=0
if (( named )); then
  secret_dir=${2:-$CHL_SECRETS_DIR}
else
  secret_dir=$(python3 -I -c 'import os, pwd, sys
try:
    print(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".config", "crewhub-loops", "secrets"))
except KeyError:
    sys.exit(1)') || { echo "gen-agent-key: this user has no entry in the password database, so there is no default folder: give <secrets-path> or set CHL_SECRETS_DIR" >&2; exit 1; }
fi
python3 - "$secret_dir" "$scope" "$name" "$rotate" "$print_digest" "$dir_fd" "$named" <<'PY'
import ctypes
import hashlib
import os
import pathlib
import re
import secrets
import stat
import sys

root, scope, name, rotate, print_digest, dir_fd, named = sys.argv[1:]
digest = None
prefix = 'chh_' if scope == 'host' else 'chl_'
path = pathlib.Path(root)
if not path.is_absolute() or (not dir_fd and any(p.is_symlink() for p in (path, *path.parents))):
    sys.exit('gen-agent-key: secrets path must be absolute and have no symlinks')
try:
    if dir_fd:  # the caller's judged descriptor: it must be a directory, and the pathname is not looked at
        directory = int(dir_fd)
        if not stat.S_ISDIR(os.fstat(directory).st_mode):
            sys.exit('gen-agent-key: --dir-fd is not a directory')
    else:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    filename = f'{scope}-{name}.key'
    temporary = f'.{scope}-{name}.{secrets.token_hex(12)}'
    try:
        if rotate == '1':
            try:
                info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    sys.exit('gen-agent-key: rotation target must be an owned regular file')
            except FileNotFoundError:
                pass
        fd = os.open(temporary, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, 'w') as output:
                generated = secrets.token_urlsafe(32)
                if re.fullmatch(r'[A-Za-z0-9_-]{43}', generated) is None:
                    raise OSError('invalid generator output')
                output.write(prefix + generated)
                output.flush()
                os.fsync(output.fileno())
                os.fchmod(output.fileno(), 0o400)
                os.fsync(output.fileno())
                # The digest of the inode this run wrote, read back from the open descriptor before the rename:
                # nothing that happens to the pathname afterwards can change it.
                data = os.pread(output.fileno(), 129, 0)
                if data != (prefix + generated).encode():
                    raise OSError('the key file does not hold what was written')
                digest = hashlib.sha256(data).hexdigest()
            if rotate == '1':
                os.replace(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory)
            else:
                # A rename that REFUSES an existing target closes the existence-check race. Linux: renameat2 with
                # RENAME_NOREPLACE (1), as always. macOS has no renameat2: renameatx_np with RENAME_EXCL (4), the same
                # promise (CL-208), taken from the system library by its full name and not from whatever the process has
                # loaded. One call, chosen by the system; when it fails there is NO second way: the key is not installed.
                if sys.platform == 'darwin':
                    rename, flag = getattr(ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True), 'renameatx_np', None), 4
                else:
                    rename, flag = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None), 1
                if rename is None:
                    raise OSError('no rename that refuses an existing target on this system')
                if rename(directory, os.fsencode(temporary), directory,
                          os.fsencode(filename), flag) != 0:
                    raise OSError(ctypes.get_errno(), 'cannot install key')
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
    finally:
        os.close(directory)
except OSError:
    hint = '' if named == '1' or dir_fd or os.path.isdir(root) else (  # CL-491 A2: the default folder is missing and nothing named a folder
        '; no key folder at ~/.config/crewhub-loops/secrets, the default when neither <secrets-path> nor CHL_SECRETS_DIR is given: give the folder where the keys are')
    sys.exit('gen-agent-key: cannot create key file (directory missing, generation failed, or refusing to overwrite target)' + hint)
print(f'gen-agent-key: wrote {path / filename} (mode 0400) in the folder {path}' + ('' if named == '1' else ' (the default, ~/.config/crewhub-loops/secrets: agents on a host whose keys live in another folder will not see this key)'))
if print_digest == '1':
    print(f'gen-agent-key: digest {digest}')
PY
