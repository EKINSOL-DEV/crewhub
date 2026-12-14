#!/usr/bin/env bash
# sensitive-paths.sh: the ONE matcher of scripts/sensitive-paths.txt (CL-678), the list next to this file. The lead's
# merge script (scripts/lead/merge.sh) and the deploy check (outside this repository) call it, so there is one list and
# one way to read it.
#
#   scripts/sensitive-paths.sh            read repository paths on stdin (one per line), print the sensitive ones
#   scripts/sensitive-paths.sh --check    only check the list; print how many patterns it holds
#
# Exit 0: done (also when no path is sensitive, and for empty input). Exit 2: the list is missing, a link, empty, or a
# line is not a valid pattern; or the input holds a NUL byte (or the control byte 0x01); or an input line starts with a
# double quote, a path git QUOTED (one line on stderr says which); nothing is printed on stdout then, so a caller must
# check the exit status. Give it git's paths unquoted, one per line:
#   git -c core.quotePath=false diff --name-only A B | scripts/sensitive-paths.sh
# (a name with a tab, a double quote or a backslash is still quoted then, and stops it: it needs a human look).
# `git diff -z` output (paths ended by NUL bytes) is NOT a supported input: it stops the matcher.
#
# The invariant:
# (i) The matcher never answers exit 0 for input it cannot read (a line that starts with a double quote, or a NUL byte).
# (ii) For readable input the answer is the same as the old line's, and where it ever differs it may differ only towards
# "sensitive": a difference in the safe direction is not a defect.
#
# It first drops what an ordinary shell can leave behind (exported shell functions, CDPATH) and
# follows a symlinked path to this file itself, so it always reads the list beside the real script. These scripts defend
# against an honest mistake: a variable inherited from a normal shell or a git hook, a stale or broken list. Whoever
# controls the operator's environment itself (PATH, the git config files, GIT_CONFIG_*) controls gh and git: out of scope.
set -euo pipefail
for fn in $(compgen -A function); do unset -f "$fn"; done
unset CDPATH
# The matcher runs in the C locale on purpose (CL-678, the coordinator's word): a path is matched byte for byte, so the answer
# never depends on the locale of whoever runs it. For a path holding bytes that are not valid UTF-8 this can only say
# "sensitive" MORE often than a UTF-8 locale would (in C, `.` matches every byte), never less; for every valid path the
# two agree.
export LC_ALL=C

fail() { echo "sensitive-paths.sh: $1" >&2; exit 2; }
self=$0
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do # a symlinked path is followed to the file itself
  [[ -L $self ]] || break
  link=$(readlink -- "$self")
  case $link in /*) self=$link ;; *) self=$(dirname -- "$self")/$link ;; esac
done
[[ ! -L $self ]] || fail "this script's path is a chain of more than 20 links"
list=$(cd -P -- "$(dirname -- "$self")" && pwd -P)/sensitive-paths.txt

[[ -f $list && ! -L $list ]] || fail "the list scripts/sensitive-paths.txt is missing (or is a link)"
patterns=()
n=0
while IFS= read -r line || [[ -n $line ]]; do
  n=$((n + 1))
  [[ $line =~ ^[[:space:]]*(#.*)?$ ]] && continue # a comment or a blank line
  [[ $line =~ ^[^[:space:]]+$ ]] || fail "line $n of the list holds a space, a tab or a carriage return"
  rc=0
  grep -Eq -- "^($line)" </dev/null 2>/dev/null || rc=$? # 1 = a valid pattern that matched nothing; 2 = an invalid one
  ((rc == 1)) || fail "line $n of the list is not a valid pattern"
  patterns+=("$line")
done <"$list"
((${#patterns[@]} > 0)) || fail "the list holds no pattern"

if [[ ${1:-} == --check ]]; then
  [[ $# -eq 1 ]] || fail "usage: sensitive-paths.sh [--check]"
  echo "sensitive-paths: ${#patterns[@]} patterns, every one valid"
  exit 0
fi
[[ $# -eq 0 ]] || fail "usage: sensitive-paths.sh [--check]"

joined=$(IFS='|'; printf '%s' "${patterns[*]}")
# the input is read ONCE into a variable, and judged as a whole BEFORE anything is printed. A shell variable cannot hold
# a NUL byte (it would be dropped), so the raw bytes pass `tr` first: every NUL becomes 0x01, which the variable keeps,
# and an input holding 0x01 is refused. A real 0x01 is refused too (the safe side: git quotes every control character)
input=$(tr '\000' '\001')
[[ -n $input ]] || exit 0
[[ $input != *$'\001'* ]] || fail "the input holds a NUL byte (or the control byte 0x01): the matcher cannot read it; give it one path per line (git diff --name-only, without -z)"
quoted=0
while IFS= read -r path; do [[ $path != \"* ]] || quoted=$((quoted + 1)); done <<<"$input"
((quoted == 0)) || fail "$quoted input line(s) start with a double quote: git quoted those paths; call git with -c core.quotePath=false, and a name that is still quoted needs a human look"
rc=0
printf '%s\n' "$input" | grep -E -- "^($joined)" || rc=$?
((rc <= 1)) || fail "the paths could not be matched"
