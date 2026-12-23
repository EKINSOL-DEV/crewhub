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
Usage: bash install-source.sh [--dir PATH] [--owner ID] [--port PORT] [--ref REF] [--commit SHA] [--no-start] [--service] [--leave-out PLUGIN] [--migrate-damaged]
Install the browser app locally on Linux/macOS, then run it in this terminal.
Requires Git, curl and uv. Python 3.13 and Node are provisioned locally if needed.
Defaults: ~/.local/share/crewhub-source, owner admin, port 8091, ref develop.
Re-running resumes installation without updating source or replacing configuration.
--service installs and starts a macOS LaunchAgent instead of running in this terminal.
--leave-out goes on although this version cannot run that plugin (repeat for more).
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
while [ $# -gt 0 ]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --no-start) start=no; shift ;;
    --service) service=yes; shift ;;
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
if [ "$service" = yes ] && [ -z "$commit" ] && [ ! -d "$install_dir/source/.git" ]; then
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
if [ -e "$install_dir" ] && [ ! -f "$install_dir/.crewhub-source-install" ]; then
  fail "directory already exists and is not a source install: $install_dir; use --dir with a new directory"
fi
mkdir -p "$install_dir" || fail "cannot make the folder $install_dir; choose another --dir"
check_install_dir
# Unix sockets have a smaller limit on macOS; reject before downloading anything.
[ "$(LC_ALL=C printf '%s' "$install_dir/run/api" | wc -c | tr -d ' ')" -lt 104 ] || fail 'installation path is too long for the agent socket; choose a shorter --dir'
for path in .downloads tools tools/{uv,node,node/bin,uv-cache,python,npm-cache} \
  source source/{.git,services,services/api,services/api/.venv,services/api/.venv/bin} \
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
  if [ -n "$locked" ]; then rmdir "$install_dir/.install-lock" || :; fi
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
trap cleanup EXIT
# mkdir is portable and atomic; never build over a concurrent installation. (A Ctrl-C between the
# two steps would leave the lock behind.)
trap '' HUP INT TERM
mkdir "$install_dir/.install-lock" 2>/dev/null || fail "another install is running; if it was interrupted, remove $install_dir/.install-lock and retry"
locked=yes
trap - HUP INT TERM
downloads=$(mktemp -d "$install_dir/.downloads.XXXXXXXX") || fail "cannot make a folder for the downloads; $retry"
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
if [ ! -d "$install_dir/source/.git" ]; then
  [ ! -e "$install_dir/source" ] || fail 'source directory is incomplete; move it aside and rerun (keep config.json and data)'
  # Checked again under .install-lock: a service never clones a moving branch.
  [ "$service" = no ] || [ -n "$commit" ] || fail '--service needs --commit with a full SHA for a new checkout (see docs/install-macos-service.md)'
  # Download and verify in the private download folder (same volume), then
  # publish with one rename: an interrupted download leaves no partial source.
  # The staged name is unique, so a checkout moved into a directory that
  # appeared at the target is recognised below and never taken for source/.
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
if [ -n "$commit" ]; then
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
export UV_PROJECT_ENVIRONMENT="$install_dir/source/services/api/.venv"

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
# CL-915: source/ can already be the new version. A start sees that when the launcher names the
# installed commit; one of an older installer names none, so it is marked now.
new=$(git -C "$install_dir/source" rev-parse HEAD) || fail "cannot read which version source/ holds; $retry"
installed=
existing= # an installation, also when its launcher is gone: the macOS service does not need it
for path in crewhub source/services/api/.venv data/state/crewhub.db; do
  if [ -e "$install_dir/$path" ]; then existing=yes; fi
done
if [ -n "$existing" ]; then
  # One that is missing or cannot be read gets replaced, as one without the line.
  installed=$(sed -n 's/^# installed: //p' "$install_dir/crewhub" 2>/dev/null) || installed=
  [ -n "$installed" ] || write_launcher unfinished
  [ "$installed" = "$new" ] || unfinished=yes
fi
# Before anything changes, ask the new version which plugin it would not run. It answers
# from an environment of its own in the download folder, beside a copy of the plugins: a program
# trusts the plugins it ships only there. (An older checkout has no check.)
if [ -f "$install_dir/source/services/api/src/crewhub_loops/plugins/check.py" ]; then
  printf 'Checking the plugins against this version; nothing is changed yet…\n'
  [ -n "$existing" ] || printf 'The first time this downloads Python and the packages: some minutes on a slow line.\n'
  check_dir=$downloads/check
  database=(--no-database)
  [ ! -e "$install_dir/data/state/crewhub.db" ] || database=(--db "$install_dir/data/state/crewhub.db")
  no_check="cannot prepare the check of the plugins. The installed program and your data were not changed; $retry"
  mkdir "$check_dir" || fail "$no_check"
  if [ -d "$install_dir/source/plugins" ]; then
    cp -RP "$install_dir/source/plugins" "$check_dir/plugins" || fail 'cannot copy the plugins to check them; see the line above. Nothing was changed'
  fi
  sync_args=(sync --quiet --locked --python 3.13 --no-dev --group build)
  ( cd "$install_dir/source/services/api" && UV_PROJECT_ENVIRONMENT="$check_dir/.venv" \
    "$uv_bin" "${sync_args[@]}" --no-install-project --no-build ) || fail "$no_check"
  ( cd "$install_dir/source/services/api" && UV_PROJECT_ENVIRONMENT="$check_dir/.venv" \
    "$uv_bin" "${sync_args[@]}" --no-editable --no-build-isolation --reinstall-package crewhub-loops-api ) || fail "$no_check"
  # An older version, when you go back to it, does not know the question about the database.
  look=()
  if grep -q -- --before-build "$install_dir/source/services/api/src/crewhub_loops/plugins/check.py"; then
    look=(--before-build ${damaged[@]+"${damaged[@]}"})
  fi
  checked=0
  # (Bash 3.2 calls an empty array unset, hence the +.)
  "$check_dir/.venv/bin/python" -I -B -m crewhub_loops.plugins.check --plugins "$check_dir/plugins" \
    ${look[@]+"${look[@]}"} "${database[@]}" ${leave_out[@]+"${leave_out[@]}"} || checked=$?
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
if [ -n "$existing" ]; then # also for a rerun of the same commit
  write_launcher unfinished
  unfinished=yes
fi
# CL-919: which commit the program itself is, for `start --after-backup` (source_errors.installed_commit).
rm -f "$install_dir/source/services/api/.venv/crewhub-commit" || fail "cannot remove the old commit of the program; $retry"
# Install wheels first, including the build backend from uv.lock.
sync_args=(sync --locked --python 3.13 --no-dev --group build)
( cd "$install_dir/source/services/api" &&
  "$uv_bin" "${sync_args[@]}" --no-install-project --no-build ) || fail "cannot install the Python packages (uv sync); $retry"
# A source update can leave pyproject.toml unchanged. Rebuild the local wheel.
( cd "$install_dir/source/services/api" &&
  "$uv_bin" "${sync_args[@]}" --no-editable --no-build-isolation --reinstall-package crewhub-loops-api ) || fail "cannot build and install the server (uv sync); $retry"
printf '%s\n' "$new" > "$install_dir/source/services/api/.venv/crewhub-commit" || fail "cannot write down the commit of the program; $retry"
( cd "$install_dir/source/apps/web" && npm ci --ignore-scripts --no-audit --no-fund ) || fail "cannot install the packages of the web app (npm ci); $retry"
( cd "$install_dir/source/apps/web" && npm run build ) || fail "cannot build the web app (npm run build); $retry"
python_bin=$install_dir/source/services/api/.venv/bin/python
"$python_bin" "$install_dir/source/clients/source_runtime.py" --root "$install_dir" init --owner "$owner" --port "$port" ||
  fail "cannot save the settings in config.json; $retry"
to_disk # all of the new version, before the launcher says so
write_launcher "$new"
unfinished=
if [ "$service" = no ]; then
printf '\nInstalled. Start/restart: %q start\n' "$install_dir/crewhub"
if [ "$start" = no ] && [ -n "${damaged[*]+x}" ]; then printf 'Only the first time, for the damaged database: add --migrate-damaged\n'; fi
printf 'Stop with Ctrl+C. This runs the browser app; host agents and background services are separate.\n'
fi
cleanup
trap - EXIT
if [ "$service" = yes ]; then exec "$install_dir/crewhub" service install ${damaged[@]+"${damaged[@]}"}; fi
if [ "$start" = yes ]; then exec "$install_dir/crewhub" start ${damaged[@]+"${damaged[@]}"}; fi
