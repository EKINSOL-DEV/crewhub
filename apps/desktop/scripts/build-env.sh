# Sourced by build-app.sh and build-sidecar.sh (CL-323 b), AFTER their entry fingerprint has passed. What a build may inherit from whoever runs it: NOTHING but the fixed list.
#
# ONE documented entry (apps/desktop/README.md):
#     /usr/bin/env -i HOME="$HOME" [BUILD_APP_KEY_PASSWORD=...] /bin/bash --noprofile --norc apps/desktop/scripts/build-app.sh --kind lab|release --out DIR ...
# `env -i` leaves HOME (and the passphrase of an update build, build-app.sh only) and nothing else; bash adds PWD, SHLVL, OLDPWD and _. Each script starts with an inline fingerprint: the environment must be exactly that list, or the script refuses (exit 2) before it runs a tool. It catches INHERITED VARIABLES; it does NOT catch exported functions, BASH_ENV or
# a clean environment started outside the entry (those run before the first line): the entry above is the only protected road. There is no marker to forge and no list of bad names to get wrong, only a list of good ones. Tools are NOT found through the environment: a PATH built here (the system folders first),
# the fixed folders below and the --tool-dir folders, UV_NO_CONFIG=1 for uv, /usr/bin/python3 for the helper scripts, and CARGO_HOME chosen by the script (--cargo-home or <cache>/cargo-home).
#
# HONEST LIMIT: this protects against ACCIDENTALLY inherited settings (a shell that exports CC, RUSTFLAGS, PYTHONPATH or a function for something else). It is not a defence against a hostile account of the
# same user: what runs before the first line of a script (BASH_ENV, a replaced /bin/bash or /usr/bin/env) is out of its reach, and so is a user-level file such as ~/.pydistutils.cfg. A RELEASE is built only on
# the clean lab Mac.

BUILD_PY3=/usr/bin/python3  # the helper scripts (bundle_tools.py ...)

# build_env_setup [--tool-dir folders...]: PATH, UV_NO_CONFIG and BUILD_TOOL_DIRS (the folders build_find_tool looks in: the given ones first, then the fixed ones). The system folders come FIRST in PATH.
build_env_setup() {
  local dir
  BUILD_TOOL_DIRS=("$@" "$HOME/.local/bin" "$HOME/.cargo/bin" /opt/homebrew/bin /usr/local/bin /Library/Frameworks/Python.framework/Versions/3.13/bin)
  PATH=/usr/bin:/bin:/usr/sbin:/sbin
  for dir in "${BUILD_TOOL_DIRS[@]}"; do
    PATH=$PATH:$dir
  done
  export PATH
  export UV_NO_CONFIG=1  # a user-level uv.toml cannot redirect the package index of the unhashed PyInstaller install
}

# build_find_tool NAME: the first BUILD_TOOL_DIRS/NAME that is an executable file; prints it.
build_find_tool() {
  local dir
  for dir in "${BUILD_TOOL_DIRS[@]}"; do
    if [ -f "$dir/$1" ] && [ -x "$dir/$1" ]; then
      echo "$dir/$1"
      return 0
    fi
  done
  return 1
}

# a --tool-dir argument: an absolute existing folder whose name has no ':' and no blank (it goes into PATH)
build_tool_dir_ok() {
  case "$1" in /*) ;; *) return 1 ;; esac
  case "$1" in *:*|*[[:space:]]*) return 1 ;; esac
  [ -d "$1" ]
}
