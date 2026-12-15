#!/usr/bin/env bash
# Local source install; deliberately separate from the signed service installer.
set -euo pipefail
umask 077

fail() { printf 'crewhub: %s\n' "$*" >&2; exit 1; }
usage() {
  cat <<'HELP'
Usage: bash install-source.sh [--dir PATH] [--owner ID] [--port PORT] [--ref REF] [--no-start]
Install the browser app locally on Linux/macOS, then run it in this terminal.
Requires Git, curl and uv. Python 3.13 and Node are provisioned locally if needed.
Defaults: ~/.local/share/crewhub-source, owner admin, port 8091, ref develop.
Re-running resumes installation without updating source or replacing configuration.
HELP
}
install_dir=${HOME:?HOME is required}/.local/share/crewhub-source
owner='admin'
port=8091
ref=develop
start=yes
while [ $# -gt 0 ]; do
  case "$1" in
    --help|-h) usage; exit 0 ;;
    --no-start) start=no; shift ;;
    --dir|--owner|--port|--ref)
      [ $# -ge 2 ] && [ -n "$2" ] || fail "$1 needs a value"
      case "$1" in
        --dir) install_dir=$2 ;;
        --owner) owner=$2 ;;
        --port) port=$2 ;;
        --ref) ref=$2 ;;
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
case "$(uname -s)" in Darwin) os=darwin ;; Linux) os=linux ;; *) fail 'this installer supports Linux and macOS; see docs/build-from-source.md' ;; esac
case "$(uname -m)" in arm64|aarch64) arch=arm64 ;; x86_64|amd64) arch=x64 ;; *) fail 'supported CPUs: x86_64 and arm64' ;; esac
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
parent=$(cd -P "${parent:-/}" && pwd -P)
install_dir=${parent%/}$tail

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
mkdir -p "$install_dir"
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
  ( set -C; : > "$install_dir/.crewhub-source-install" )
fi
mkdir -p "$install_dir/tools"
# mkdir is portable and atomic; never build over a concurrent installation.
mkdir "$install_dir/.install-lock" 2>/dev/null || fail "another install is running; if it was interrupted, remove $install_dir/.install-lock and retry"
cleanup() {
  if [ -n "${launcher_tmp:-}" ]; then rm -f "$launcher_tmp"; fi
  if [ -n "${downloads:-}" ]; then rm -rf "$downloads"; fi
  rmdir "$install_dir/.install-lock"
}
launcher_tmp=
downloads=
trap cleanup EXIT
downloads=$(mktemp -d "$install_dir/.downloads.XXXXXXXX")
fetch() { curl --fail --show-error --silent --location --proto '=https' --tlsv1.2 --retry 3 "$1" -o "$2"; }
verify_archive() {
  if command -v sha256sum >/dev/null; then sha256sum -c selected.sha256; else shasum -a 256 -c selected.sha256; fi
}

github_base=https://github.com
origin=$github_base/EKINSOL-DEV/crewhub.git
if [ ! -d "$install_dir/source/.git" ]; then
  [ ! -e "$install_dir/source" ] || fail 'source directory is incomplete; move it aside and rerun (keep config.json and data)'
  printf 'Downloading CrewHub (%s)…\n' "$ref"
  git clone --depth 1 --branch "$ref" "$origin" "$install_dir/source"
else
  [ "$(git -C "$install_dir/source" remote get-url origin)" = "$origin" ] || fail 'source checkout has an unexpected origin'
  printf 'Resuming the existing checkout; --ref, --owner and --port do not replace saved choices.\n'
fi

# A resumed install must not replace the environment or web assets of a live server.
python_bin=$install_dir/source/services/api/.venv/bin/python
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
' "$install_dir/run/api"
elif [ -e "$install_dir/run/api" ]; then
  fail 'cannot check the existing socket without the installed Python; stop the server before repairing this install'
fi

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
  ( cd "$downloads"
    fetch "$github_base/astral-sh/uv/releases/download/$uv_version/$archive" "$archive"
    printf '%s  %s\n' "$uv_sha256" "$archive" > selected.sha256
    verify_archive
    tar -xzf "$archive" "uv-$target/uv"
    mv "uv-$target/uv" "$install_dir/tools/uv"
  )
  uv_bin=$install_dir/tools/uv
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
  fetch "https://nodejs.org/dist/v$node_version/SHASUMS256.txt" "$downloads/SHASUMS256.txt"
  ( cd "$downloads"
    awk -v file="$archive" '$2 == file { print }' SHASUMS256.txt > selected.sha256
    [ "$(wc -l < selected.sha256 | tr -d ' ')" = 1 ] || fail 'Node checksum is missing or ambiguous'
    verify_archive
    tar -xzf "$archive"
    rm -rf "$install_dir/tools/node"
    mv "node-v${node_version}-${os}-${arch}" "$install_dir/tools/node"
  )
  # The earlier probe may have cached an older system Node before this directory existed.
  hash -r
  node_ok || fail 'Node could not run; install a supported Node.js runtime and rerun'
fi
export UV_CACHE_DIR="$install_dir/tools/uv-cache"
export UV_PYTHON_INSTALL_DIR="$install_dir/tools/python"
export npm_config_cache="$install_dir/tools/npm-cache"
printf 'Installing locked dependencies and building the web app…\n'
( cd "$install_dir/source/services/api"; "$uv_bin" sync --locked --python 3.13 )
( cd "$install_dir/source/apps/web"; npm ci --ignore-scripts; npm run build )
python_bin=$install_dir/source/services/api/.venv/bin/python
"$python_bin" "$install_dir/source/clients/source_runtime.py" --root "$install_dir" init --owner "$owner" --port "$port"
check_launcher
launcher_tmp=$(mktemp "$install_dir/.crewhub.XXXXXXXX")
cat > "$launcher_tmp" <<'LAUNCHER'
#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd -P)
exec "$root/source/services/api/.venv/bin/python" "$root/source/clients/source_runtime.py" --root "$root" "$@"
LAUNCHER
chmod 700 "$launcher_tmp"
check_launcher
mv -f "$launcher_tmp" "$install_dir/crewhub"
launcher_tmp=
printf '\nInstalled. Start/restart: "%s/crewhub" start\n' "$install_dir"
printf 'Stop with Ctrl+C. This runs the browser app; host agents and background services are separate.\n'
cleanup
trap - EXIT
if [ "$start" = yes ]; then exec "$install_dir/crewhub" start; fi
