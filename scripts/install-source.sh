#!/usr/bin/env bash
# Local source install; deliberately separate from the signed service installer.
set -euo pipefail
umask 077

fail() { printf 'crewhub: %s\n' "$*" >&2; exit 1; }
usage() {
  cat <<'HELP'
Usage: bash install-source.sh [--dir PATH] [--owner ID] [--port PORT] [--ref REF] [--no-start]
Install the browser app locally on Linux/macOS, then run it in this terminal.
Requires Git and curl. uv, Python 3.13 and Node are provisioned locally if needed.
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
[ ! -L "$install_dir" ] || fail 'installation directory must not be a symbolic link'
if [ -e "$install_dir" ] && [ ! -f "$install_dir/.crewhub-source-install" ]; then
  fail "directory already exists and is not a source install: $install_dir; use --dir with a new directory"
fi
mkdir -p "$install_dir"
install_dir=$(cd "$install_dir" && pwd -P)
# Unix sockets have a smaller limit on macOS; reject before downloading anything.
[ "$(LC_ALL=C printf '%s' "$install_dir/run/api" | wc -c | tr -d ' ')" -lt 104 ] || fail 'installation path is too long for the agent socket; choose a shorter --dir'
touch "$install_dir/.crewhub-source-install"
mkdir -p "$install_dir/tools"
# mkdir is portable and atomic; never build over a concurrent installation.
mkdir "$install_dir/.install-lock" 2>/dev/null || fail "another install is running; if it was interrupted, remove $install_dir/.install-lock and retry"
cleanup() { rm -rf "$install_dir/.downloads"; rmdir "$install_dir/.install-lock"; }
trap cleanup EXIT
mkdir -p "$install_dir/.downloads"
fetch() { curl --fail --show-error --silent --location --proto '=https' --tlsv1.2 --retry 3 "$1" -o "$2"; }

if [ ! -d "$install_dir/source/.git" ]; then
  [ ! -e "$install_dir/source" ] || fail 'source directory is incomplete; move it aside and rerun (keep config.json and data)'
  printf 'Downloading CrewHub (%s)…\n' "$ref"
  git clone --depth 1 --branch "$ref" https://github.com/EKINSOL-DEV/crewhub.git "$install_dir/source"
else
  [ "$(git -C "$install_dir/source" remote get-url origin)" = 'https://github.com/EKINSOL-DEV/crewhub.git' ] || fail 'source checkout has an unexpected origin'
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
  printf 'Installing uv locally…\n'
  fetch https://astral.sh/uv/0.12.16/install.sh "$install_dir/.downloads/uv.sh"
  UV_UNMANAGED_INSTALL="$install_dir/tools" sh "$install_dir/.downloads/uv.sh"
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
  fetch "https://nodejs.org/dist/v$node_version/$archive" "$install_dir/.downloads/$archive"
  fetch "https://nodejs.org/dist/v$node_version/SHASUMS256.txt" "$install_dir/.downloads/SHASUMS256.txt"
  ( cd "$install_dir/.downloads"
    awk -v file="$archive" '$2 == file { print }' SHASUMS256.txt > selected.sha256
    [ "$(wc -l < selected.sha256 | tr -d ' ')" = 1 ] || fail 'Node checksum is missing or ambiguous'
    if command -v sha256sum >/dev/null; then sha256sum -c selected.sha256; else shasum -a 256 -c selected.sha256; fi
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
cat > "$install_dir/crewhub" <<'LAUNCHER'
#!/usr/bin/env bash
set -euo pipefail
root=$(cd "$(dirname "$0")" && pwd -P)
exec "$root/source/services/api/.venv/bin/python" "$root/source/clients/source_runtime.py" --root "$root" "$@"
LAUNCHER
chmod 700 "$install_dir/crewhub"
printf '\nInstalled. Start/restart: "%s/crewhub" start\n' "$install_dir"
printf 'Stop with Ctrl+C. This runs the browser app; host agents and background services are separate.\n'
cleanup
trap - EXIT
if [ "$start" = yes ]; then exec "$install_dir/crewhub" start; fi
