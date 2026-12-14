# Sourced by build-app.sh and build-sidecar.sh (CL-323 a, CL-361). A PRIVATE temp folder for one build, made by the script itself.
#
# An inherited TMPDIR is never trusted and never deleted: it is whatever the person's shell happened to export. The build makes ITS OWN folder through `build_tmp.py make` (a random name
# `crewhub-build.XXXXXX`, mode 0700, and a marker file inside that holds a random 128-bit token), keeps the path in `build_tmp_made` and the token in `build_tmp_token` (both assigned HERE from the
# helper's answer, never read from the environment, both READONLY at once), points TMPDIR at the folder for the tools it runs, and the EXIT trap removes THAT folder and nothing else.
# Provenance is proved by the token, not by the shape of a name, the owner or an inode number (the outside review, PR 703: a variable pointed at another owned folder of the right shape got it deleted; CL-361: a
# removed folder can come back with the SAME inode, and a path can be swapped between a check and an `rm`):
#   1. the variables are readonly from the moment they are set: no later code of this script can point the cleanup somewhere else;
#   2. `build_tmp.py clean` opens the folder once, checks owner, mode and the token ON THAT DESCRIPTOR and removes the children relative to it: no gap between the check and the delete, and a
#      folder that did not get the token from `make` (a recycled inode included) is left alone; only the final, by-name `rmdir` of the by then EMPTY folder goes by path (see build_tmp.py);
#   3. every command is an absolute path (/usr/bin/python3) and the test brackets are `[[ ]]` keywords.
# (An earlier attempt, PR 694, verified an inherited TMPDIR by a prefix and deleted it recursively: `/tmp/crewhub-build.X/../../home/person/Documents` passed. Not this.)
#
# What this does NOT cover: a shell that exports functions or BASH_ENV can act before this script starts (README, "The one entry"). The `unset -f` below removes functions of the names used here.
#
# Use:  . "$here/build-tmp.sh"; build_tmp_make || fail "..."; trap build_tmp_clean EXIT
# `build_tmp_make [BASE] [UNAME]`: BASE defaults to the PLATFORM'S REAL temp folder, chosen by `/usr/bin/uname -s` (an absolute program, nothing from the environment): macOS `/private/tmp`
# (there `/tmp` is a link to it, and a link is refused), Linux `/tmp`; any other kernel is refused. That one string is used everywhere: the checks here, `build_tmp.py` (which opens the parent
# without following a link), the marker, the shape tests, TMPDIR. A base named by the CALLER is checked the same way and a link there stays refused.
# TEST SEAM (CL-368): the second argument names the uname program (the test passes a fake one). It is an argument of the call, never read from the environment, and build-app.sh and
# build-sidecar.sh never pass it (test_build_tmp.py pins that in their text): a real build cannot reach it.

unset -f unset command builtin readonly export local build_tmp_platform_base build_tmp_make build_tmp_clean 2>/dev/null
unset build_tmp_made build_tmp_token build_tmp_helper   # an inherited variable of these names (exported or not) is dropped before anything is assigned
build_tmp_made=
build_tmp_token=
build_tmp_helper=${BASH_SOURCE[0]%/*}/build_tmp.py   # next to this file; BASH_SOURCE is the shell's own, not the environment's

# the platform's real temp folder from the kernel's name; $1 = the uname program
build_tmp_platform_base() {
  local kernel
  kernel=$("$1" -s 2>/dev/null) || return 1
  case "$kernel" in
    Darwin) builtin printf '%s' /private/tmp ;;
    Linux) builtin printf '%s' /tmp ;;
    *) return 1 ;;   # a kernel this was not written for: no guess
  esac
}

build_tmp_make() {
  local base=${1:-} uname_program=${2:-/usr/bin/uname} out made token
  [[ -z "$build_tmp_made" ]] || return 1   # one folder per script; the variable is readonly once set
  if [[ -z "$base" ]]; then
    base=$(build_tmp_platform_base "$uname_program") || return 1
  fi
  # the base: an absolute path to a real folder (not a link), sticky or ours
  [[ "$base" == /* && -d "$base" && ! -L "$base" && ( -k "$base" || -O "$base" ) ]] || return 1
  out=$(/usr/bin/python3 "$build_tmp_helper" make "$base") || return 1
  made=${out%%$'\t'*}
  token=${out#*$'\t'}
  [[ "$made" == /*/crewhub-build.[A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9] && "$token" =~ ^[0-9a-f]{32}$ ]] || return 1
  build_tmp_made=$made
  build_tmp_token=$token
  readonly build_tmp_made build_tmp_token build_tmp_helper
  export TMPDIR=$made
}

build_tmp_clean() {
  [[ -n "$build_tmp_made" && -n "$build_tmp_token" ]] || return 0
  case "$build_tmp_made" in
    /*/crewhub-build.[A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9]) ;;
    *) return 0 ;;   # not the shape the helper makes: nothing is deleted (the helper checks again)
  esac
  case "$build_tmp_made" in */../*|*/./*|*//*) return 0 ;; esac
  # the token goes on STDIN (a command line is visible in ps); the helper deletes nothing it cannot prove is ours and says why on stderr
  builtin printf '%s\n' "$build_tmp_token" | /usr/bin/python3 "$build_tmp_helper" clean "$build_tmp_made" || builtin echo "build-tmp: the cleanup helper failed: $build_tmp_made was left in place, nothing was deleted by this step" >&2
  return 0
}
