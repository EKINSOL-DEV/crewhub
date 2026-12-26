#!/usr/bin/env bash
# Local source install; deliberately separate from the signed service installer.
# Every step that can fail has its own `|| fail`, with a sentence that names it: do not lean on set -e.
# In a ( ... ) block before || it does nothing, so such a block holds one step: ( cd DIR && step ).
set -euo pipefail
umask 077

fail() { printf 'crewhub: %s\n' "$*" >&2; exit 1; }
retry='solve what is said above, then run this installer again'
usage() {
  cat <<'HELP'
Usage: bash install-source.sh [--dir PATH] [--owner ID] [--port PORT] [--ref REF] [--commit SHA] [--no-start] [--service] [--leave-out PLUGIN] [--migrate-damaged] [--update] [--replace-my-changes]
Install the browser app locally on Linux/macOS, then run it in this terminal.
Requires Git, curl and uv. Python 3.13 and Node are provisioned locally if needed.
Defaults: ~/.local/share/crewhub-source, owner admin, port 8091, ref develop.
Re-running resumes installation without updating source or replacing configuration.
--update installs the newest version (or --ref, --commit) beside the present one and then switches to it.
--service installs and starts a macOS LaunchAgent instead of running in this terminal.
--leave-out goes on although this version cannot run that plugin (repeat for more).
--replace-my-changes goes on although you changed files of CrewHub itself; yours are kept in a copy.
--migrate-damaged goes on, this once, although the database is damaged already: more of it can get lost.
HELP
}
install_dir=${HOME:?HOME is required}/.local/share/crewhub-source
owner='admin'
port=8091
ref=develop
commit=
ref_given=no
start=yes
service=no
leave_out=()
damaged=()
update=no
replace=()
while [ $# -gt 0 ]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --no-start) start=no; shift ;;
    --service) service=yes; shift ;;
    --update) update=yes; shift ;;
    --replace-my-changes) replace=(--replace-my-changes); shift ;;
    --migrate-damaged) damaged=(--migrate-damaged); shift ;;
    --leave-out=?*) leave_out+=("$1"); shift ;;
    --dir|--owner|--port|--ref|--commit|--leave-out)
      [ $# -ge 2 ] && [ -n "$2" ] || fail "$1 needs a value"
      case "$1" in
        --dir) install_dir=$2 ;;
        --owner) owner=$2 ;;
        --port) port=$2 ;;
        --ref) ref=$2; ref_given=yes ;;
        --commit) commit=$2 ;;
        --leave-out) leave_out+=("--leave-out=$2") ;;
      esac
      shift 2 ;;
    *) fail "unknown option: $1 (use --help)" ;;
  esac
done
[[ $owner =~ ^[a-z0-9][a-z0-9-]{1,31}$ ]] || fail 'owner must be 2–32 lowercase letters, digits or hyphens, starting with a letter or digit'
case "$owner" in system|legacy-import|owner-unset|crewhub-lead|postman|team-probe|builder) fail 'choose a different owner ID; this name is reserved' ;; esac
[[ $port =~ ^[0-9]{1,5}$ ]] || fail 'port must be a number from 1024 to 65535'
port=$((10#$port))
[ "$port" -ge 1024 ] && [ "$port" -le 65535 ] || fail 'port must be from 1024 to 65535'
[[ $ref != -* ]] || fail 'ref cannot start with a dash'
if [ -n "$commit" ]; then
  [[ $commit =~ ^[0-9a-f]{40}$ ]] || fail '--commit must be a full lowercase 40-character commit SHA'
  [ "$ref_given" = no ] || fail 'choose --commit or --ref, not both'
fi
case "$(uname -s)" in Darwin) os=darwin ;; Linux) os=linux ;; *) fail 'this installer supports Linux and macOS; see docs/build-from-source.md' ;; esac
case "$(uname -m)" in arm64|aarch64) arch=arm64 ;; x86_64|amd64) arch=x64 ;; *) fail 'supported CPUs: x86_64 and arm64' ;; esac
if [ "$service" = yes ]; then
  [ "$os" = darwin ] || fail '--service currently supports macOS only'
  [ "$start" = yes ] || fail '--service cannot be combined with --no-start'
  # A background service never builds a moving branch.
  [ "$ref_given" = no ] || fail '--service needs --commit with a full SHA, not --ref'
fi
for tool in git curl tar; do command -v "$tool" >/dev/null || fail "install $tool first, then rerun this command"; done
command -v sha256sum >/dev/null || command -v shasum >/dev/null || fail 'install sha256sum or shasum first'
[[ $install_dir = /* ]] || install_dir=$PWD/$install_dir
[[ $install_dir/ != */../* ]] || fail 'installation path cannot contain a ".." component'
while [[ $install_dir = */ ]]; do install_dir=${install_dir%/}; done
[ -n "$install_dir" ] || fail 'cannot install into /'
# Resolve only existing ancestors so the install directory itself stays visible to -L.
parent=${install_dir%/*}
while [ -n "$parent" ] && [ ! -d "$parent" ]; do parent=${parent%/*}; done
tail=${install_dir#"$parent"}
parent=$(cd -P "${parent:-/}" && pwd -P) || fail "cannot open the folder above $install_dir; choose another --dir"
install_dir=${parent%/}$tail
if [ "$service" = yes ] && [ -z "$commit" ] && [ ! -e "$install_dir/source/.git" ] && [ ! -e "$install_dir/versions" ]; then
  fail '--service needs --commit with a full SHA for a new checkout (see docs/install-macos-service.md)'
fi

check_path() {
  [ ! -L "$1" ] || fail "refusing symbolic link: $1"
  [ ! -e "$1" ] || [ -O "$1" ] || fail "path is not owned by the current user: $1"
}
check_install_dir() {
  local path=$install_dir
  # Reject links even above the first directory we write into.
  while [ -n "$path" ]; do
    [ ! -L "$path" ] || fail "refusing symbolic link: $path"
    path=${path%/*}
  done
  check_path "$install_dir"
  path=${install_dir%/*}
  while [ -n "$path" ] && [ ! -e "$path" ]; do path=${path%/*}; done
  path=${path:-/}
  check_path "$path"
}
check_launcher() {
  check_install_dir
  check_path "$install_dir/crewhub"
  [ ! -e "$install_dir/crewhub" ] || [ -f "$install_dir/crewhub" ] || fail 'expected a regular launcher file'
}
check_launcher
check_path "$install_dir/.crewhub-source-install"
# CL-926: `source` is the version itself, and after the first update a link to one in versions/.
# Only our own kind of link: any other one is refused below, as before.
layout=folder
see_layout() {
  local to
  layout=folder
  [ -L "$install_dir/source" ] || return 0
  to=$(readlink "$install_dir/source") || return 0
  if [[ $to =~ ^versions/[A-Za-z0-9][A-Za-z0-9._-]*$ ]] && [ -d "$install_dir/$to" ] && [ ! -L "$install_dir/$to" ]; then
    layout=versions
  fi
}
see_layout
# An empty folder is as good as none: a run that was killed before it wrote the mark leaves one.
empty_folder() (
  [ -d "$1" ] && [ -r "$1" ] || exit 1
  shopt -s nullglob dotglob
  set -- "$1"/*
  [ $# = 0 ]
)
if [ -e "$install_dir" ] && [ ! -f "$install_dir/.crewhub-source-install" ] && ! empty_folder "$install_dir"; then
  fail "directory already exists and is not a source install: $install_dir; use --dir with a new directory"
fi
mkdir -p "$install_dir" || fail "cannot make the folder $install_dir; choose another --dir"
check_install_dir
# Unix sockets have a smaller limit on macOS; reject before downloading anything.
[ "$(LC_ALL=C printf '%s' "$install_dir/run/api" | wc -c | tr -d ' ')" -lt 104 ] || fail 'installation path is too long for the agent socket; choose a shorter --dir'
[ "$layout" = versions ] || check_path "$install_dir/source"
for path in .downloads tools tools/{uv,node,node/bin,uv-cache,python,npm-cache} \
  versions source/{.git,services,services/api,services/api/.venv,services/api/.venv/bin} \
  source/{apps,apps/web,apps/web/dist,apps/web/node_modules} \
  config.json data data/{state,uploads} run; do
  check_path "$install_dir/$path"
done
if [ ! -e "$install_dir/.crewhub-source-install" ]; then
  ( set -C && : > "$install_dir/.crewhub-source-install" ) || fail "cannot write in $install_dir; $retry"
fi
mkdir -p "$install_dir/tools" || fail "cannot make the folder $install_dir/tools; $retry"
cleanup() {
  trap '' HUP INT TERM # a second Ctrl-C must not leave the lock and the downloads behind
  if [ -n "${launcher_tmp:-}" ]; then rm -f "$launcher_tmp" || :; fi
  if [ -n "${downloads:-}" ]; then
    # A read-only folder in the copy of a plugin cannot be removed.
    if [ -d "$downloads/check/plugins" ]; then chmod -R u+rwX "$downloads/check/plugins" || :; fi
    rm -rf "$downloads" || :
  fi
  if [ -n "$locked" ]; then rm -f "$install_dir/.install-lock" || :; fi
  if [ -n "${name:-}" ]; then
    {
      printf 'crewhub: the update is not finished. The installed version was not replaced, and your data was not changed.\n'
      printf 'What was made of the new one stays in %q and is never used. To try again:\n    %s\n' "$build" "$again"
    } >&2 || :
  fi
  if [ -n "$unfinished" ]; then
    printf 'crewhub: the update is not finished. CrewHub refuses to start until this installer has run to its end.\n' >&2 || :
  fi
  trap - HUP INT TERM # the server that starts next must hear them
}
# For a power cut: what comes next must not reach the disk before what was written until now. Only
# the disk of this installation: another one can be slow or gone. (Apple's sync ignores the option.
# It also starts the writing and does not wait, so a cut in the first seconds can still lose the mark.)
to_disk() { sync -f "$install_dir" 2>/dev/null || sync || fail "cannot save everything to the disk (sync); $retry"; }
# The launcher says what is installed (source_errors.half_updated): a commit, or `unfinished`. An
# older installer writes no such line. Always a new whole file moved in place: a start may read it.
write_launcher() {
  local text='#!/usr/bin/env bash
# installed: '"$1"'
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd -P)
exec "$root/source/services/api/.venv/bin/python" "$root/source/clients/source_runtime.py" --root "$root" "$@"'
  check_launcher
  launcher_tmp=$(mktemp "$install_dir/.crewhub.XXXXXXXX") || fail "cannot make a file for the launcher; $retry"
  printf '%s\n' "$text" > "$launcher_tmp" || fail "cannot write the launcher; $retry"
  [ "$(cat "$launcher_tmp"; printf x)" = "$text"$'\n'x ] || fail 'cannot write the launcher'
  chmod 700 "$launcher_tmp" || fail "cannot make the launcher a program; $retry"
  check_launcher
  mv -f "$launcher_tmp" "$install_dir/crewhub" || fail "cannot put the launcher in place; $retry"
  launcher_tmp=
  # What the end says must be what a start does from now on, also when the flush below fails.
  if [ "$1" = unfinished ]; then unfinished=yes; else unfinished=; fi
  to_disk
}
launcher_tmp=
locked=
downloads=
unfinished=
name= # of the new version, until it is the installed one
trap cleanup EXIT
# CL-926. The lock is flock(2) on the installation folder (clients/source_files.py): no installer
# runs beside another one, or beside a CrewHub that runs or starts. The kernel lets go of it when
# this script and every program that it started have ended, so a kill leaves nothing behind.
exec 9<"$install_dir" || fail "cannot open the folder $install_dir; $retry"
# So Git may not leave a watcher or a cleanup running: that one would hold it for ever.
export GIT_CONFIG_COUNT=3 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=false \
  GIT_CONFIG_KEY_1=gc.autoDetach GIT_CONFIG_VALUE_1=false \
  GIT_CONFIG_KEY_2=maintenance.autoDetach GIT_CONFIG_VALUE_2=false
hold_folder() {
  local python said
  for python in "$install_dir/source/services/api/.venv/bin/python" python3; do
    said=$("$python" -I -B -c '
import fcntl
word = "held"
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    try:
        fcntl.flock(9, fcntl.LOCK_SH | fcntl.LOCK_NB)
        word = "crewhub"
    except BlockingIOError:
        word = "installer"
except OSError:
    word = "unknown"
print("lock", word)
' 2>/dev/null) || said=
    case "$said" in 'lock '*) printf '%s' "${said#lock }"; return ;; esac
  done
  # No Python yet: a first installation on Linux, or one whose environment is gone.
  if ! command -v flock >/dev/null; then printf unknown
  elif flock -xn 9; then printf held
  elif flock -sn 9; then printf crewhub
  else printf installer; fi
}
folder_lock=$(hold_folder)
case "$folder_lock" in
  crewhub)
    stop='press Ctrl+C in its terminal'
    if [ "$os" = darwin ]; then stop="$stop, or stop the background service with: $(printf %q "$install_dir/crewhub") service stop"; fi
    fail "CrewHub is running or starting, or another crewhub command is still open. Nothing was changed. Stop it first: $stop. Then run this installer again" ;;
  installer) fail 'another install is running, or a program that it started is. Nothing was changed; wait until it has ended and run this installer again' ;;
esac
# `.install-lock` is for the versions from before that lock: they only look whether it exists. Ours
# is a file with this text, an older installer makes a folder. One of ours is left over when we hold
# the lock. Never take over anything else. (A Ctrl-C between the two steps would leave it behind.)
lock_text='Made by install-source.sh while it runs.'
take_mark() {
  local mark=$install_dir/.install-lock found
  if ( set -C && printf '%s\n' "$lock_text" > "$mark" ) 2>/dev/null; then return 0; fi
  [ "$folder_lock" = held ] && [ -f "$mark" ] && [ ! -L "$mark" ] && [ -O "$mark" ] || return 1
  found=$(cat "$mark") || return 1
  case "$lock_text" in "$found"*) ;; *) return 1 ;; esac # (a kill can also have cut it off)
}
trap '' HUP INT TERM
take_mark || fail "another install is running; if it was interrupted, remove $install_dir/.install-lock and retry"
locked=yes
trap - HUP INT TERM
# A killed run leaves its downloads, some hundreds of MB, and since CL-926 it can leave the copy of
# the database on which it tried the update. Only one that is ours beyond doubt goes; any
# other one is named and stays. Whatever goes wrong here does not stop the update.
downloads_text='Downloads of install-source.sh; it can hold a copy of your data. The next run removes this folder: '
clear_downloads() {
  local path python left=
  for path in "$install_dir"/.downloads.*; do
    if [ -e "$path" ] || [ -L "$path" ]; then left=yes; fi
  done
  [ -n "$left" ] || return 0
  for python in "$install_dir/source/services/api/.venv/bin/python" python3; do
    [ "$("$python" -I -B -c 'print("ok")' 2>/dev/null)" = ok ] || continue
    "$python" -I -B - "$install_dir" "$folder_lock" "$downloads_text" <<'CLEAR_DOWNLOADS' || :
import os, re, shutil, stat, sys

MARK = ".made-by"

def doubt(root, name, lock, text):
    """Why this one is not removed, or None. Everything must hold, looked at and not believed."""
    path = os.path.join(root, name)
    if not re.fullmatch(r"[.]downloads[.][A-Za-z0-9]{8}", name):
        return "its name is not one of ours"
    here = os.lstat(path)
    if not stat.S_ISDIR(here.st_mode):
        return "it is not a folder"
    if here.st_uid != os.getuid():
        return "it belongs to somebody else"
    try:
        mark = os.open(os.path.join(path, MARK), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with open(mark, "rb") as file:
            said = file.read(1000)
    except OSError:
        said = b""
    if said != (text + name + "\n").encode():
        return "it has no mark of this installer"
    if lock != "held":
        return "this disk cannot tell whether another installer still uses it"
    if here.st_dev != os.lstat(root).st_dev or mounted(path):
        return "a part of it is on another disk"
    return None

def mounted(path):
    """A disk or a folder from elsewhere that is mounted inside: what is on it is not ours."""
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as file:
            places = [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]) for line in file]
    except OSError:
        places = []  # a Mac: there every mounted disk has a number of its own, see below
    return any(place == path or place.startswith(path + "/") for place in places)

def measure(path, device):
    """The size, and every folder made ours to empty. Follows no link."""
    size = 0
    for folder, folders, files in os.walk(path, onerror=stop):
        for name in folders + files:
            one = os.lstat(os.path.join(folder, name))
            if one.st_dev != device:
                raise OSError("a part of it is on another disk")
            if stat.S_ISDIR(one.st_mode):
                os.chmod(os.path.join(folder, name), 0o700)
            size += one.st_blocks * 512
    return size

def stop(error):
    raise error

def clear(root, lock, text):
    for name in sorted(os.listdir(root)):
        if not name.startswith(".downloads."):
            continue
        path = os.path.join(root, name)
        try:
            why = doubt(root, name, lock, text)
            if why is None:
                size = measure(path, os.lstat(root).st_dev)
                # The mark goes last: cut off here, the next run goes on with it.
                for inside in os.listdir(path):
                    one = os.path.join(path, inside)
                    if inside == MARK:
                        continue
                    if os.path.isdir(one) and not os.path.islink(one):
                        shutil.rmtree(one)
                    else:
                        os.unlink(one)
                os.unlink(os.path.join(path, MARK))
                os.rmdir(path)
                print(f"Removed the downloads of a run that was cut off: {path} ({size / 1e6:.0f} MB)")
                continue
        except OSError as error:
            why = error.strerror or str(error)
        print(f"Left alone: {path} ({why}). It can hold a copy of your data. CrewHub does not need it; look inside before you remove it.")

if __name__ == "__main__":
    clear(*sys.argv[1:])
CLEAR_DOWNLOADS
    return 0
  done
  printf 'Not looked at: %s (no Python yet). It can hold a copy of your data.\n' "$install_dir/.downloads.*"
}
clear_downloads
find_python() {
  local python
  for python in "$install_dir/source/services/api/.venv/bin/python" python3; do
    [ "$("$python" -I -B -c 'import sys; print("ok" if sys.version_info >= (3, 9) else "old")' 2>/dev/null)" = ok ] || continue
    printf '%s' "$python"
    return 0
  done
  return 1
}
# A switch that was cut off: the version that was coming is whole, so it finishes or undoes it.
if [ -e "$install_dir/versions/.switch" ]; then
  settled=
  for path in "$install_dir"/versions/*/; do
    [ -f "$path.crewhub-complete" ] && [ -f "${path}clients/source_update.py" ] || continue
    [ -x "${path}services/api/.venv/bin/python" ] || continue
    "${path}services/api/.venv/bin/python" -E -s -B "${path}clients/source_update.py" settle "$install_dir" ||
      fail "the last update stopped in the middle of the switch, and that cannot be put right now; $retry"
    settled=yes
    break
  done
  [ -n "$settled" ] || fail "the last update stopped in the middle of the switch, and no whole version is left in $install_dir/versions"
  see_layout
fi
if [ -e "$install_dir/versions" ] && [ ! -e "$install_dir/source" ]; then
  fail "$install_dir/source is gone. It is a link to one of the folders in $install_dir/versions; make it again, or move that folder aside"
fi
downloads=$(mktemp -d "$install_dir/.downloads.XXXXXXXX") || fail "cannot make a folder for the downloads; $retry"
printf '%s%s\n' "$downloads_text" "${downloads##*/}" > "$downloads/.made-by" || fail "cannot write in $downloads; $retry"
fetch() {
  local url=$1 output=$2 hosts redirects=0 status next headers=$downloads/headers
  # Follow only the expected release/CDN hosts, validating each hop BEFORE curl.
  case "$url" in
    https://github.com/*) hosts=github ;;
    https://nodejs.org/*) hosts=node ;;
    *) fail 'download URL is not an allowed release source' ;;
  esac
  while :; do
    case "$hosts:$url" in
      github:https://github.com/*|github:https://release-assets.githubusercontent.com/*|github:https://objects.githubusercontent.com/*|node:https://nodejs.org/*) ;;
      *) fail 'download redirect leaves the allowed HTTPS release hosts' ;;
    esac
    status=$(curl -q -fsS --proto '=https' --proto-redir '=https' --tlsv1.2 \
      --retry 3 --connect-timeout 10 --max-time 120 --dump-header "$headers" --write-out '%{http_code}' "$url" -o "$output") ||
      fail "cannot download $url; $retry"
    case "$status" in
      200) return ;;
      301|302|303|307|308)
        [ "$redirects" -lt 5 ] || fail 'too many release download redirects'
        next=$(awk '
          /^HTTP\// { location=""; count=0 }
          tolower($0) ~ /^location:/ { sub(/^[^:]*:[ \t]*/, ""); sub(/\r$/, ""); location=$0; count++ }
          END { if (count != 1) exit 1; print location }
        ' "$headers") || fail 'release redirect has no unique Location'
        case "$next" in *[[:space:]]*) fail 'invalid release redirect Location' ;; esac
        url=$next
        redirects=$((redirects + 1)) ;;
      *) fail 'release download did not return HTTP 200' ;;
    esac
  done
}
verify_archive() {
  if command -v sha256sum >/dev/null; then sha256sum -c selected.sha256; else shasum -a 256 -c selected.sha256; fi
}

# Darwin tools: an executable may only be the Command Line Tools installer stub.
if [ "$os" = darwin ]; then
require_macos_python() {
  local proof
  proof=$(/usr/bin/python3 -I -B -c 'print("crewhub-python-ok")' 2>/dev/null) || proof=
  [ "$proof" = crewhub-python-ok ] || fail 'Run xcode-select --install, finish installing Command Line Tools and retry.'
}
fi
# End Darwin tools
github_base=https://github.com
origin=$github_base/EKINSOL-DEV/crewhub.git
download_source() {
  staged=$(mktemp -d "$downloads/checkout.XXXXXXXX") || fail "cannot make a folder for the source; $retry"
  if [ -n "$commit" ]; then
    printf 'Downloading CrewHub commit %s…\n' "$commit"
    git init --quiet "$staged" || fail "cannot prepare the download of the source (git init); $retry"
    git -C "$staged" remote add origin "$origin" || fail "cannot prepare the download of the source (git remote); $retry"
    GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -C "$staged" \
      -c protocol.allow=never -c protocol.https.allow=always -c http.followRedirects=false \
      fetch --depth 1 origin "$commit" || fail "cannot download commit $commit (git fetch); $retry"
    git -C "$staged" checkout --detach --quiet FETCH_HEAD || fail "cannot unpack commit $commit (git checkout); $retry"
    [ "$(git -C "$staged" rev-parse HEAD)" = "$commit" ] || fail 'downloaded source does not match the pinned commit'
    # A failed status is a failure, not an empty (clean) answer.
    staged_status=$(git -C "$staged" status --porcelain --untracked-files=normal) || fail 'cannot read the status of the downloaded source'
    [ -z "$staged_status" ] || fail 'downloaded source has local changes; check your git configuration (filters, hooks) and rerun'
  else
    printf 'Downloading CrewHub (%s)…\n' "$ref"
    git clone --depth 1 --branch "$ref" "$origin" "$staged" || fail "cannot download $ref (git clone); $retry"
  fi
}
coming= # with --update: the commit that was downloaded, in $staged
if [ "$update" = yes ] && [ -e "$install_dir/source" ]; then
  [ "$service" = no ] || [ -n "$commit" ] || fail '--service needs --commit with a full SHA for an update (see docs/install-macos-service.md)'
  download_source
  coming=$(git -C "$staged" rev-parse HEAD) || fail "cannot read which version was downloaded; $retry"
elif [ "$layout" = versions ]; then
  if [ -n "$commit" ] && [ "$(cat "$install_dir/source/.crewhub-complete" 2>/dev/null)" != "$commit" ]; then
    fail 'another version is installed; add --update to install this commit'
  fi
  printf 'This does not update CrewHub; for that, add --update. --ref, --owner and --port do not replace saved choices.\n'
elif [ ! -d "$install_dir/source/.git" ]; then
  [ ! -e "$install_dir/source" ] || fail 'source directory is incomplete; move it aside and rerun (keep config.json and data)'
  # Checked again under .install-lock: a service never clones a moving branch.
  [ "$service" = no ] || [ -n "$commit" ] || fail '--service needs --commit with a full SHA for a new checkout (see docs/install-macos-service.md)'
  # Download and verify in the private download folder (same volume), then
  # publish with one rename: an interrupted download leaves no partial source.
  # The staged name is unique, so a checkout moved into a directory that
  # appeared at the target is recognised below and never taken for source/.
  download_source
  # We hold .install-lock; still never move into or over an existing path.
  [ ! -e "$install_dir/source" ] && [ ! -L "$install_dir/source" ] || fail 'source directory appeared during download; nothing was replaced'
  # Darwin publication: no fallback. Only execute the helper in this staged checkout.
  if [ "$os" = darwin ]; then
    publisher=$staged/scripts/publish_source_macos.py
    require_macos_python
    # (Every step in this block has its own fail.)
    if ! (
    # Keep recovery advice local to publication. The helper supplies its own
    # specific refusal when the OS rejects the rename.
    fail() {
      if [ -n "$remedy" ]; then printf 'crewhub: %s, so %s.\n' "$1" "$remedy" >&2; fi
      exit 1
    }
    remedy='run xcode-select --install, finish installing Command Line Tools and retry'
    [ -x /usr/bin/python3 ] || fail 'macOS needs Python 3 from Command Line Tools to publish source safely'
    remedy='use a newer reviewed revision and retry'
    [ -f "$publisher" ] && [ ! -L "$publisher" ] && [ ! -L "$staged/scripts" ] || fail 'this checkout lacks the macOS exclusive publication helper'
    remedy=
    /usr/bin/python3 -I -B "$publisher" "$staged" "$install_dir/source" || fail 'exclusive source publication failed'
    ); then fail "cannot put the downloaded source in place; $retry"; fi
  else
  mv "$staged" "$install_dir/source" || fail "cannot put the downloaded source in place; $retry"
  # mv moves INTO a directory that appeared after the check instead of failing;
  # rename(2) cannot replace a non-empty one. Refuse anything but our checkout.
  if [ -L "$install_dir/source" ] || [ -e "$install_dir/source/${staged##*/}" ] || [ ! -d "$install_dir/source/.git" ]; then
    # Take our checkout back out of a directory that appeared; leave theirs as it was.
    if [ -e "$install_dir/source/${staged##*/}" ]; then
      mv "$install_dir/source/${staged##*/}" "$staged" || fail "source directory appeared during download; remove ${staged##*/} from it"
    fi
    fail "source directory appeared during download; the checkout was not published, nothing was replaced"
  fi
  fi # Darwin publication
else
  [ "$(git -C "$install_dir/source" remote get-url origin)" = "$origin" ] || fail 'source checkout has an unexpected origin'
  # An older installer fetched in place; an interrupted fetch left no commit.
  git -C "$install_dir/source" rev-parse --verify --quiet HEAD >/dev/null || fail 'source checkout is incomplete; move it aside and rerun (keep config.json and data)'
  printf 'Resuming the existing checkout; --ref, --owner and --port do not replace saved choices.\n'
fi
if [ -n "$commit" ] && [ -z "$coming" ] && [ "$layout" = folder ]; then
  [ "$(git -C "$install_dir/source" rev-parse HEAD)" = "$commit" ] || fail 'source checkout does not match the pinned commit; use a new --dir or explicitly update the stopped checkout'
  source_status=$(git -C "$install_dir/source" status --porcelain --untracked-files=normal) || fail 'cannot read the status of the source checkout'
  [ -z "$source_status" ] || fail 'pinned source checkout has local changes; preserve them and use a clean checkout'
fi

# A resumed install must not replace the environment or web assets of a live server.
if [ "$service" = yes ] && [ ! -f "$install_dir/source/clients/source_service.py" ]; then
  fail 'this checkout predates service support; stop CrewHub, update its source checkout, then rerun (see docs/install-macos-service.md)'
fi
python_bin=$install_dir/source/services/api/.venv/bin/python
not_stopped="CrewHub must be stopped first, and that is not certain. Nothing was changed; $retry"
# Darwin ownership: select the check supported by the installed parser. A
# damaged or missing virtual environment must not skip the preflight.
if [ "$os" = darwin ]; then
  verify_service=$service
  if [ -e "$install_dir/.service-orphan.plist" ] || [ -L "$install_dir/.service-orphan.plist" ]; then
    verify_service=yes
  fi
  for path in .service-claim.lock .service-claim .service-command.lock logs/service.log; do
    if [ -e "$install_dir/$path" ] || [ -L "$install_dir/$path" ]; then verify_service=yes; fi
  done
  if [ -f "$install_dir/source/clients/source_service.py" ] &&
     { [ ! -x "$python_bin" ] || [ -f "$install_dir/source/scripts/publish_source_macos.py" ]; }; then
    verify_service=yes
  fi
  if [ ! -x "$python_bin" ]; then
    require_macos_python
    python_bin=/usr/bin/python3
  fi
  # A zero-byte executable can return success under Bash. Require a positive
  # result from the actual socket probe and inspect the installed parser.
  if ! mac_probe=$("$python_bin" -I -B - "$install_dir" "$service" "$verify_service" <<'MAC_PROBE'
import errno, os, socket, subprocess, sys
from pathlib import Path

def probe(root, requested, trace):
    repair = "crewhub: Stop CrewHub, back up the installation and use a newer reviewed revision."
    mode = "foreground"
    if (root / "source/clients/source_service.py").is_file():
        result = subprocess.run(
            [sys.executable, "-E", "-s", "-B", str(root / "source/clients/source_runtime.py"),
             "--root", str(root), "service", "check-stopped", "--help"],
            capture_output=True,
        )
        if result.returncode or b"check-stopped" not in result.stdout:
            sys.exit(repair)
        if b"--check-ownership" in result.stdout.split():
            mode = "ownership"
        else:
            # A stopped service can leave a log, command lock or orphan record.
            # Only a smoke claim needs a check this parser cannot perform.
            markers = (".service-claim.lock", ".service-claim")
            if any(os.path.lexists(root / name) for name in markers):
                sys.exit("crewhub: Let the smoke check finish and verify its claim is cleared before retrying.")
            mode = "legacy"
    elif requested or trace:
        sys.exit(repair)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(1)
        try:
            client.connect(str(root / "run/api"))
        except OSError as exc:
            if exc.errno not in (errno.ENOENT, errno.ECONNREFUSED):
                sys.exit("crewhub: Check access to the local socket and stop CrewHub before retrying.")
        else:
            sys.exit("crewhub: Before retrying, stop the foreground server with Ctrl+C or run "
                     "/usr/bin/python3 -E -s -B source/clients/source_runtime.py --root . service stop "
                     "from the installation directory.")
    return "crewhub-socket-ok " + mode

if __name__ == "__main__":
    print(probe(Path(sys.argv[1]), sys.argv[2] == "yes", sys.argv[3] == "yes"))
MAC_PROBE
  ); then fail "$not_stopped"; fi
  case "$mac_probe" in
    'crewhub-socket-ok ownership') verify_service=yes ;;
    'crewhub-socket-ok legacy'|'crewhub-socket-ok foreground') verify_service=no ;;
    *) fail 'Repair the installed Python interpreter and retry the installation.' ;;
  esac
fi
if [ "$os" = darwin ] && [ "$verify_service" = yes ]; then
  [ -f "$install_dir/source/clients/source_service.py" ] || fail 'cannot verify service ownership with this checkout'
  preflight=$python_bin
  if [ ! -x "$preflight" ]; then preflight=/usr/bin/python3; fi
  if ! ownership_proof=$(
  "$preflight" -E -s -B "$install_dir/source/clients/source_runtime.py" --root "$install_dir" service check-stopped --check-ownership
  ); then fail "$not_stopped"; fi
  [ "$ownership_proof" = crewhub-ownership-ok ] || fail 'Repair the installed Python interpreter and retry the ownership check.'
else
# Retain the preflight that validates the plist and refuses a loaded job.
if [ "$os" = darwin ] && [ -x "$python_bin" ] && [ -f "$install_dir/source/clients/source_service.py" ]; then
  "$python_bin" "$install_dir/source/clients/source_runtime.py" --root "$install_dir" service check-stopped || fail "$not_stopped"
fi
fi # Darwin ownership
# Darwin already probed this socket with the selected interpreter.
if [ "$os" != darwin ]; then
if [ -x "$python_bin" ]; then
  "$python_bin" -I -c '
import errno, socket, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
    probe.settimeout(1)
    try:
        probe.connect(sys.argv[1])
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ECONNREFUSED):
            sys.exit("crewhub: cannot check whether this install is running; stop the server and check its socket before retrying")
    else:
        sys.exit("crewhub: this install is running; stop it with Ctrl+C before reinstalling")
' "$install_dir/run/api" || fail "$not_stopped"
elif [ -e "$install_dir/run/api" ]; then
  fail 'cannot check the existing socket without the installed Python; stop the server before repairing this install'
fi
fi # End socket selection

# Ignore settings from an unrelated uv project, including user-level config files.
while IFS= read -r uv_setting; do unset "$uv_setting"; done < <(compgen -v UV_)
export UV_NO_CONFIG=1

# Prefer a working uv; otherwise keep its installation out of the user's PATH/profile.
if command -v uv >/dev/null; then
  uv_bin=$(command -v uv)
elif [ -x "$install_dir/tools/uv" ]; then
  uv_bin=$install_dir/tools/uv
else
  uv_version=0.12.16
  # The Docker image digest does not authenticate these release archives.
  case "$os-$arch" in
    linux-x64)    target=x86_64-unknown-linux-gnu; uv_sha256=8e5c6e5523dffc2dcf615bd995554c84c9feb4e577808a3fb8698a639d3f8d9c ;;
    linux-arm64)  target=aarch64-unknown-linux-gnu; uv_sha256=36d913ee9c647481d64f1a0a0485f85ff2feaee605c341fc22e73398f9212c26 ;;
    darwin-x64)   target=x86_64-apple-darwin; uv_sha256=a42bcc9ce97eb8b364d7f162233a9c6b8c0ee25388e551d362809795127e0c31 ;;
    darwin-arm64) target=aarch64-apple-darwin; uv_sha256=b6e03fae61704b1aa622f12b792a69483e837b83068e44f4fd34f8a07a8f74a3 ;;
  esac
  [[ $uv_sha256 =~ ^[0-9a-f]{64}$ ]] || fail "missing pinned SHA-256 for uv $uv_version ($target); install uv first"
  archive=uv-$target.tar.gz
  fetch "$github_base/astral-sh/uv/releases/download/$uv_version/$archive" "$downloads/$archive"
  printf '%s  %s\n' "$uv_sha256" "$archive" > "$downloads/selected.sha256" || fail "cannot write the checksum of uv; $retry"
  ( cd "$downloads" && verify_archive ) || fail "the download of uv does not have the right checksum and was not used; $retry"
  ( cd "$downloads" && tar -xzf "$archive" "uv-$target/uv" ) || fail "cannot unpack uv; $retry"
  mv "$downloads/uv-$target/uv" "$install_dir/tools/uv" || fail "cannot put uv in place; $retry"
  uv_bin=$install_dir/tools/uv
fi
export UV_CACHE_DIR="$install_dir/tools/uv-cache"
export UV_PYTHON_INSTALL_DIR="$install_dir/tools/python"
existing= # an installation, also when its launcher is gone: the macOS service does not need it
for path in crewhub source/services/api/.venv data/state/crewhub.db; do
  if [ -e "$install_dir/$path" ]; then existing=yes; fi
done
# CL-962: CrewHub ran here (its note says so) and its database is not there: an update has nothing
# to copy and nothing to migrate. Without the start command the installer goes on: that makes it.
if [ -x "$install_dir/crewhub" ] && [ -s "$install_dir/has-run.json" ] &&
  ! grep -q '"quiet": true' "$install_dir/has-run.json" && [ ! -s "$install_dir/data/state/crewhub.db" ]; then
  fail "CrewHub ran here before, but its database is not there: $install_dir/data/state/crewhub.db. The installed program and your data were not changed. Put it back first; $install_dir/crewhub start says more"
fi
# CL-926: an update is built in a folder of its own, and `source` points at it when it is whole.
# `here`: a first installation, or the same version once more, is built in source/ itself.
plan=here
steps= # the folder with source_update.py: always that of the version that comes
if [ -n "$coming" ]; then
  steps=$staged/clients
  [ -f "$steps/source_update.py" ] || fail 'that version is from before this way of updating. To go back to one you had: crewhub go-back'
elif [ "$layout" = versions ]; then
  steps=$install_dir/source/clients
  if [ ! -f "$steps/source_update.py" ]; then steps=; plan=same; fi
elif [ -n "$existing" ]; then
  for path in HEAD refs/crewhub/pulled; do
    git -C "$install_dir/source" cat-file -e "$path:clients/source_update.py" 2>/dev/null || continue
    git -C "$install_dir/source" archive --format=tar -o "$downloads/steps.tar" "$path" clients || fail "cannot read the new version from Git; $retry"
    mkdir "$downloads/steps" || fail "cannot make a folder in $downloads; $retry"
    tar -xf "$downloads/steps.tar" -C "$downloads/steps" || fail "cannot unpack the steps of the update; $retry"
    steps=$downloads/steps/clients
    break
  done
fi
if [ -n "$steps" ]; then
  if steps_python=$(find_python); then
    plan=$("$steps_python" -E -s -B "$steps/source_update.py" plan "$install_dir" ${coming:+--commit "$coming"} ${replace[@]+"${replace[@]}"}) ||
      fail "the update stopped before anything was built; $retry"
  else
    [ "$layout" = folder ] && [ -z "$coming" ] || fail 'an update needs Python 3.9 or newer; install python3 first'
  fi
fi
build=$install_dir/source
case "$plan" in
  same) printf 'This version is installed already.\n' ;;
  here)
    new=$(git -C "$install_dir/source" rev-parse HEAD) || fail "cannot read which version source/ holds; $retry"
    # What was downloaded is the installed version, but what is built here is what source/ holds now.
    # Only what `git stash push` takes counts as a change: else they are refused again and again.
    # The commands may never wipe anything: a plain checkout would, a file that .gitignore names.
    if [ -n "$coming" ]; then
      mine=$(git -C "$install_dir/source" diff --name-only --diff-filter=a HEAD) || fail "cannot read the status of the source checkout; $retry"
      if [ "$new" != "$coming" ] || [ -n "$mine" ]; then
        source_git="    git -C $(printf %q "$install_dir/source")"
        aside=
        if [ -n "$mine" ]; then
          aside=$'\n'$(printf '%s\n' "$mine" | sed 's/^/    /')$'\nThis puts your changes aside inside Git. To get them back later: git stash pop\n'"$source_git stash push"
        fi
        fail "The downloaded version is not the one in the source folder, or that folder has changes of your own. Nothing was changed. If you changed something there, save it first. Then put the folder back on that version and try again.$aside"$'\n'"$source_git checkout --no-overwrite-ignore $coming"
      fi
    fi ;;
  'build '*)
    new=${plan#build }
    from=$install_dir/source
    pulled=(--pulled)
    if [ -n "$coming" ]; then from=$staged; pulled=(); fi
    git -C "$from" archive --format=tar -o "$downloads/source.tar" "$new" || fail "cannot read the new version from Git; $retry"
    name=$("$steps_python" -E -s -B "$steps/source_update.py" fill "$install_dir" --commit "$new" --archive "$downloads/source.tar" ${pulled[@]+"${pulled[@]}"}) || { name=; fail "the update stopped before anything was built; $retry"; }
    build=$install_dir/versions/$name
    # From the new folder: source/ is the old version again, with the old installer.
    again="bash $(printf %q "$build/scripts/install-source.sh") --dir $(printf %q "$install_dir")${coming:+ --update}${commit:+ --commit $commit}"
    if [ "$service" = yes ]; then again="$again --service"; fi
    # Everything that was asked: without --ref it would install another version, without --no-start start it.
    if [ "$ref_given" = yes ]; then again="$again --ref $(printf %q "$ref")"; fi
    if [ "$start" = no ]; then again="$again --no-start"; fi
    for option in ${leave_out[@]+"${leave_out[@]}"} ${replace[@]+"${replace[@]}"} ${damaged[@]+"${damaged[@]}"}; do
      again="$again $(printf %q "$option")"
    done
    plan=build ;;
  *) fail 'the update could not be planned' ;;
esac
export UV_PROJECT_ENVIRONMENT="$build/services/api/.venv"
# Install wheels first, including the build backend from uv.lock.
install_server() {
  local sync_args=(sync --locked --python 3.13 --no-dev --group build)
  ( cd "$build/services/api" &&
    "$uv_bin" "${sync_args[@]}" --no-install-project --no-build ) || fail "cannot install the Python packages (uv sync); $retry"
  # A source update can leave pyproject.toml unchanged. Rebuild the local wheel.
  ( cd "$build/services/api" &&
    "$uv_bin" "${sync_args[@]}" --no-editable --no-build-isolation --reinstall-package crewhub-loops-api ) || fail "cannot build and install the server (uv sync); $retry"
  printf '%s\n' "$new" > "$build/services/api/.venv/crewhub-commit" || fail "cannot write down the commit of the program; $retry"
}
if [ "$plan" != same ]; then # until "End of the build"
# CL-915: source/ can already be the new version. A start sees that when the launcher names the
# installed commit; one of an older installer names none, so it is marked now.
installed=
if [ -n "$existing" ] && [ "$plan" = here ]; then
  # One that is missing or cannot be read gets replaced, as one without the line.
  installed=$(sed -n 's/^# installed: //p' "$install_dir/crewhub" 2>/dev/null) || installed=
  [ -n "$installed" ] || write_launcher unfinished
  [ "$installed" = "$new" ] || unfinished=yes
fi
# Before anything changes, ask the new version which plugin it would not run. It answers
# from an environment of its own in the download folder, beside a copy of the plugins: a program
# trusts the plugins it ships only there. (An older checkout has no check.) A version in a folder of
# its own answers from there.
if [ -f "$build/services/api/src/crewhub_loops/plugins/check.py" ]; then
  printf 'Checking the plugins against this version; nothing is changed yet…\n'
  [ -n "$existing" ] || printf 'The first time this downloads Python and the packages: some minutes on a slow line.\n'
  check_dir=$downloads/check
  database=(--no-database)
  [ ! -e "$install_dir/data/state/crewhub.db" ] || database=(--db "$install_dir/data/state/crewhub.db")
  no_check="cannot prepare the check of the plugins. The installed program and your data were not changed; $retry"
  mkdir "$check_dir" || fail "$no_check"
  if [ "$plan" = build ]; then
    install_server
    check_python=$build/services/api/.venv/bin/python
    check_plugins=$build/plugins
  else
  if [ -d "$install_dir/source/plugins" ]; then
    cp -RP "$install_dir/source/plugins" "$check_dir/plugins" || fail 'cannot copy the plugins to check them; see the line above. Nothing was changed'
  fi
  sync_args=(sync --quiet --locked --python 3.13 --no-dev --group build)
  ( cd "$install_dir/source/services/api" && UV_PROJECT_ENVIRONMENT="$check_dir/.venv" \
    "$uv_bin" "${sync_args[@]}" --no-install-project --no-build ) || fail "$no_check"
  ( cd "$install_dir/source/services/api" && UV_PROJECT_ENVIRONMENT="$check_dir/.venv" \
    "$uv_bin" "${sync_args[@]}" --no-editable --no-build-isolation --reinstall-package crewhub-loops-api ) || fail "$no_check"
  check_python=$check_dir/.venv/bin/python
  check_plugins=$check_dir/plugins
  fi
  # An older version, when you go back to it, does not know the question about the database.
  look=()
  if grep -q -- --before-build "$build/services/api/src/crewhub_loops/plugins/check.py"; then
    look=(--before-build ${damaged[@]+"${damaged[@]}"})
  fi
  # CL-926: it also migrates a copy of the database, on this disk; `downloads` goes in the end.
  if grep -q -- --trial-in "$build/services/api/src/crewhub_loops/plugins/check.py"; then
    look+=(--trial-in "$check_dir")
  fi
  checked=0
  # (Bash 3.2 calls an empty array unset, hence the +.)
  "$check_python" -I -B -m crewhub_loops.plugins.check --plugins "$check_plugins" \
    ${look[@]+"${look[@]}"} "${database[@]}" ${leave_out[@]+"${leave_out[@]}"} || checked=$?
  if [ "$checked" != 0 ] && [ "$plan" = build ]; then exit 1; fi # what goes on is said at the end
  if [ "$checked" != 0 ]; then
    unfinished= # the message below says what to do
    {
      printf 'crewhub: stopped before the installation. Nothing was changed: not the installed program, not your data.\n'
      if [ -n "$existing" ] && [ "$installed" != "$new" ]; then
        printf 'CrewHub does not start now: source/ is already the new version, and with it the installed one could\n'
        printf 'change your data so that you cannot go back. First do one of these:\n'
        # Never "start as usual": an update that was cut off can have changed the program already.
        printf -- '- Go back: check out the version you had, then run its installer. Do not start before that.\n'
        # (No comments and no <placeholders> in a command: the shell of a Mac refuses them.)
        if [[ $installed =~ ^[0-9a-f]{40}$ ]]; then
          printf '    git -C %q checkout %s\n' "$install_dir/source" "$installed"
          offline='After the checkout, do this instead of running the installer.' # that version knows it
        else
          printf '  This lists the commits; check one out with "git checkout" in that folder:\n'
          printf '    git -C %q reflog\n' "$install_dir/source"
          offline='Do this instead of the two commands above.'
        fi
        option=
        if [ "$os" = darwin ] && { [ "$service" = yes ] || [ -e "$install_dir/.service-orphan.plist" ] ||
          PYTHONPATH=$install_dir/source/clients "$check_dir/.venv/bin/python" -B -c 'import pathlib, sys, source_errors
sys.exit(not source_errors.service_plist(pathlib.Path(sys.argv[1])).exists())' "$install_dir"; }; then
          option=' --service'
        fi
        printf '  Then the installer of that version:\n'
        printf '    bash %q --dir %q%s\n' "$install_dir/source/scripts/install-source.sh" "$install_dir" "$option"
        printf -- '- No network? %s It copies the database first and then tries to start:\n' "$offline"
        printf '    %q %q --root %q start --after-backup\n' "$install_dir/source/services/api/.venv/bin/python" \
          "$install_dir/source/clients/source_runtime.py" "$install_dir"
      fi
      printf -- '- Go on: solve what is said above, then rerun the installer.\n'
    } >&2
    exit 1
  fi
fi
# Locked dependencies need recent Node patches, not just major 22 or 24.
node_ok() { node -e 'const [a,b,c]=process.versions.node.split(".").map(Number); process.exit(a===22&&(b>22||b===22&&c>=2)||a===24&&b>=15||a>=26?0:1)' >/dev/null 2>&1 && command -v npm >/dev/null; }
if ! node_ok; then
  export PATH="$install_dir/tools/node/bin:$PATH"
fi
if ! node_ok; then
  node_version=24.21.0
  archive=node-v${node_version}-${os}-${arch}.tar.gz
  printf 'Installing Node.js %s locally…\n' "$node_version"
  fetch "https://nodejs.org/dist/v$node_version/$archive" "$downloads/$archive"
  # Fixed release hashes from nodejs.org, reviewed with the installer.
  case "$os-$arch" in
    linux-x64)    node_sha256=6e1db87ef58b8819e5d5402eff1536491b18edd8eb7bee5ef7897876e88dc5ff ;;
    linux-arm64)  node_sha256=724282c3b43aec998aa9527380465b45d229e021b58035f5f4f63095eabfe5d5 ;;
    darwin-x64)   node_sha256=1462cb3b3046b815cf8ea436d3da450ec1a9f11dac7e5a46b0ada5305d7e8097 ;;
    darwin-arm64) node_sha256=bed7eea5325e1108f32ce5228ddd6a5f0f08a499ee42aa7442aea583702f6057 ;;
  esac
  [[ $node_sha256 =~ ^[0-9a-f]{64}$ ]] || fail 'missing pinned Node SHA-256'
  printf '%s  %s\n' "$node_sha256" "$archive" > "$downloads/selected.sha256" || fail "cannot write the checksum of Node.js; $retry"
  ( cd "$downloads" && verify_archive ) || fail "the download of Node.js does not have the right checksum and was not used; $retry"
  ( cd "$downloads" && tar -xzf "$archive" ) || fail "cannot unpack Node.js; $retry"
  rm -rf "$install_dir/tools/node" || fail "cannot remove the old Node.js in tools/node; $retry"
  mv "$downloads/node-v${node_version}-${os}-${arch}" "$install_dir/tools/node" || fail "cannot put Node.js in place; $retry"
  # The earlier probe may have cached an older system Node before this directory existed.
  hash -r
  node_ok || fail 'Node could not run; install a supported Node.js runtime and rerun'
fi
# Ignore inherited npm settings and user config that could select another registry
# or enable audit/update requests. Package tarball URLs remain locked by package-lock.
while IFS= read -r npm_setting; do unset "$npm_setting"; done < <(compgen -v | LC_ALL=C grep -i '^npm_config_')
export npm_config_cache="$install_dir/tools/npm-cache"
export npm_config_registry=https://registry.npmjs.org
: > "$downloads/npm-userconfig" || fail "cannot write the settings of npm; $retry"
: > "$downloads/npm-globalconfig" || fail "cannot write the settings of npm; $retry"
export npm_config_userconfig="$downloads/npm-userconfig"
export npm_config_globalconfig="$downloads/npm-globalconfig"
export npm_config_audit=false
export npm_config_update_notifier=false
export npm_config_fund=false
printf 'Installing locked dependencies and building the web app…\n'
web=$build/apps/web
if [ "$plan" = build ]; then
  # In the downloads: the hundreds of MB that only the build needs go with them.
  web=$downloads/web/apps/web
  mkdir "$downloads/web" || fail "cannot make a folder in $downloads; $retry"
  tar -xf "$downloads/source.tar" -C "$downloads/web" || fail "cannot unpack the source of the web app; $retry"
  # With the screens of the own plugins.
  mkdir -p "$downloads/web/plugins" || fail "cannot make a folder in $downloads; $retry"
  cp -RP "$build/plugins/." "$downloads/web/plugins/" || fail "cannot copy the plugins for the web app; $retry"
else
  if [ -n "$existing" ]; then # also for a rerun of the same commit
    write_launcher unfinished
    unfinished=yes
  fi
  # CL-919: which commit the program itself is, for `start --after-backup` (source_errors.installed_commit).
  rm -f "$build/services/api/.venv/crewhub-commit" || fail "cannot remove the old commit of the program; $retry"
  install_server
fi
( cd "$web" && npm ci --ignore-scripts --no-audit --no-fund ) || fail "cannot install the packages of the web app (npm ci); $retry"
( cd "$web" && npm run build ) || fail "cannot build the web app (npm run build); $retry"
if [ "$plan" = build ]; then mv "$web/dist" "$build/apps/web/dist" || fail "cannot put the web app in place; $retry"; fi
fi # End of the build
if [ "$plan" = same ] && [ ! -f "$build/clients/source_runtime.py" ]; then fail 'the installed version is not whole; install one again with --update'; fi
python_bin=$build/services/api/.venv/bin/python
"$python_bin" "$build/clients/source_runtime.py" --root "$install_dir" init --owner "$owner" --port "$port" ||
  fail "cannot save the settings in config.json; $retry"
if [ "$plan" = here ]; then
  to_disk # all of the new version, before the launcher says so
  write_launcher "$new"
  unfinished=
else
  if [ "$plan" = build ]; then
    "$python_bin" -E -s -B "$build/clients/source_update.py" switch "$install_dir" --name "$name" --commit "$new" ||
      fail "the new version is whole, but it could not take the place of the old one; $retry"
    name=
  fi
  # The start command starts what `source` is. It is only made again when it could not.
  if ! grep -qF 'source_runtime.py" --root "$root" "$@"' "$install_dir/crewhub" 2>/dev/null || [ ! -x "$install_dir/crewhub" ] ||
     grep -q '^# installed: unfinished' "$install_dir/crewhub"; then
    new=$(cat "$install_dir/source/.crewhub-complete") || fail "cannot read which version is installed; $retry"
    write_launcher "$new"
  fi
  "$python_bin" -E -s -B "$install_dir/source/clients/source_update.py" tell "$install_dir" || : # only a look
fi
if [ "$service" = no ]; then
printf '\nInstalled. Start/restart: %q start\n' "$install_dir/crewhub"
if [ "$start" = no ] && [ -n "${damaged[*]+x}" ]; then printf 'Only the first time, for the damaged database: add --migrate-damaged\n'; fi
printf 'Stop with Ctrl+C. This runs the browser app; host agents and background services are separate.\n'
fi
cleanup
trap - EXIT
exec 9<&- # what starts now takes the lock for itself
unset "${!GIT_CONFIG_@}"
if [ "$service" = yes ]; then exec "$install_dir/crewhub" service install ${damaged[@]+"${damaged[@]}"}; fi
if [ "$start" = yes ]; then exec "$install_dir/crewhub" start ${damaged[@]+"${damaged[@]}"}; fi
