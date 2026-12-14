#!/bin/bash
# Build the frozen sidecar (CL-297 S2): a Python 3.13 venv with the API's locked dependencies and PyInstaller, then the onedir bundle.
#   /usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc apps/desktop/scripts/build-sidecar.sh [--out DIR] [--cache DIR] [--kind lab|release] [--tool-dir DIR]...     (the ONE entry, CL-323 b: the only protected road)
# --out    where the venv, the work folder and the bundle go (default: apps/desktop/build, git-ignored)
# --kind   release (the default) or lab: ONLY the lab kind freezes apps/desktop/sidecar/sidecar_lab.py (the lab's extra `serve` options, CL-401) into the sidecar
# --cache  uv, pip and PyInstaller caches (default: <out>/cache): nothing is written outside --out
# --tool-dir  a folder (absolute) to look for uv and python3.13 in, before the fixed ones (~/.local/bin, ~/.cargo/bin, /opt/homebrew/bin, /usr/local/bin, the python.org 3.13 framework)
# Needs: uv and python3.13, found ONLY in those folders (UV and PYTHON313 in the environment are not read). Prints "SIDECAR BUILD: YES|NO ..." on its last line.
set -u
_label="SIDECAR BUILD"; _extra=
# >>> entry fingerprint (CL-323 b): the same text in build-app.sh and build-sidecar.sh (a test compares them). It refuses an environment with names outside the fixed list; it does not catch exported functions, BASH_ENV or a clean environment started outside the entry.
_bad=
_env=$(/usr/bin/env) || _bad=" (env failed)"
_rest=$_env$'\n'
while [[ -n $_rest ]]; do
  _line=${_rest%%$'\n'*}
  _rest=${_rest#*$'\n'}
  _name=${_line%%=*}
  case " HOME PWD OLDPWD SHLVL _ __CF_USER_TEXT_ENCODING$_extra " in *" $_name "*) ;; *) _bad="$_bad ${_name:0:40}" ;; esac
done
[[ $HOME == /* && -d $HOME ]] || _bad="$_bad HOME(not an absolute folder)"
if [[ -n $_bad ]]; then
  /usr/bin/printf '%s: NO (not started through the single entry; the environment holds names outside the fixed list:%s. Start it as: /usr/bin/env -i HOME="$HOME" /bin/bash --noprofile --norc <this script> ...; nothing was built)\n' "$_label" "$_bad"
  exit 2
  /bin/kill -KILL $$  # a last stop if `exit` did not end the script; not a promise against exported functions
fi
unset _bad _env _rest _line _name _label _extra
# <<< entry fingerprint
case $0 in */*) here=${0%/*} ;; *) here=. ;; esac
here=$(cd "$here" && pwd)
. "$here/build-env.sh"
. "$here/sidecar-kind.sh"
repo=$(cd "$here/../../.." && pwd)
out=$here/../build
cache=; kind=release; tool_dirs=()
while [ $# -gt 0 ]; do
  case "$1" in
    --out) out=${2:-}; shift 2 ;;
    --cache) cache=${2:-}; shift 2 ;;
    --kind) kind=${2:-}; case "$kind" in lab|release) ;; *) echo "SIDECAR BUILD: NO (--kind must be lab or release)"; exit 2 ;; esac; shift 2 ;;
    --tool-dir) build_tool_dir_ok "${2:-}" || { echo "SIDECAR BUILD: NO (--tool-dir must be an absolute existing folder without ':' or blank)"; exit 2; }; tool_dirs+=("$2"); shift 2 ;;
    *) echo "SIDECAR BUILD: NO (unknown argument $1)"; exit 2 ;;
  esac
done
build_env_setup ${tool_dirs[@]+"${tool_dirs[@]}"}
mkdir -p "$out" || { echo "SIDECAR BUILD: NO (cannot make $out)"; exit 1; }
out=$(cd "$out" && pwd)
[ -n "$cache" ] || cache=$out/cache
fail() { echo "SIDECAR BUILD: NO ($1)"; exit 1; }
# CL-323 (a): a private temp folder of our own (build-tmp.sh); an inherited TMPDIR is never used or deleted
. "$here/build-tmp.sh"
build_tmp_make || fail "no private temp folder"
trap build_tmp_clean EXIT
uv=$(build_find_tool uv) || fail "no uv (looked in: ${BUILD_TOOL_DIRS[*]}; --tool-dir adds a folder)"
py=$(build_find_tool python3.13) || fail "no python3.13 (looked in: ${BUILD_TOOL_DIRS[*]}; --tool-dir adds a folder)"
export UV_CACHE_DIR=$cache/uv PIP_CACHE_DIR=$cache/pip PYINSTALLER_CONFIG_DIR=$cache/pyinstaller PYTHONDONTWRITEBYTECODE=1
"$uv" venv --clear --python "$py" "$out/venv" >/dev/null || fail "uv venv"
( cd "$repo/services/api" && "$uv" export --frozen --no-dev --no-hashes --no-emit-project -o "$out/requirements.txt" >/dev/null ) || fail "uv export"
"$uv" pip install --python "$out/venv/bin/python" -r "$out/requirements.txt" >/dev/null || fail "install of the locked dependencies"
"$uv" pip install --python "$out/venv/bin/python" "pyinstaller==6.16.0" >/dev/null || fail "install of PyInstaller (with its own dependencies)"  # CL-409: ONE exact version (the one whose bootloader the outside review read: no blanket close of inherited descriptors, which the setup run's lock depends on); a new version is a reviewed change here
"$uv" pip install --python "$out/venv/bin/python" --no-deps "$repo/services/api" >/dev/null || fail "install of the api"
# CL-447: a stale marker of an earlier build never vouches for this one: it must be GONE (not a file, not a link) before PyInstaller runs, or the build stops
rm -f "$out/$SIDECAR_KIND_FILE" || fail "cannot remove the old kind marker $out/$SIDECAR_KIND_FILE"
{ [ ! -e "$out/$SIDECAR_KIND_FILE" ] && [ ! -L "$out/$SIDECAR_KIND_FILE" ]; } || fail "the old kind marker $out/$SIDECAR_KIND_FILE is still there"
start=$(date +%s)
CHL_SIDECAR_KIND="$kind" "$out/venv/bin/pyinstaller" --noconfirm --distpath "$out/dist" --workpath "$out/work" "$repo/apps/desktop/sidecar/crewhub-sidecar.spec" >"$out/pyinstaller.log" 2>&1 \
  || { tail -8 "$out/pyinstaller.log"; fail "pyinstaller (log: $out/pyinstaller.log)"; }
secs=$(( $(date +%s) - start ))
bin=$out/dist/crewhub-sidecar/crewhub-sidecar
[ -x "$bin" ] || fail "no binary"
line=$("$bin" selftest 2>&1 | tail -1)
case "$line" in
  "selftest ok"*) ;;
  *) echo "$line"; fail "selftest" ;;
esac
size=$(du -sk "$out/dist/crewhub-sidecar" | cut -f1)
# CL-447: the kind marker, written LAST (a failed build leaves none), after the old one was removed at the start of the build
printf '%s\n' "$kind" >"$out/$SIDECAR_KIND_FILE" || fail "cannot write the kind marker"
echo "SIDECAR BUILD: YES size=$((size / 1024))MB build=${secs}s bin=$bin $line"
