# CL-610.20: the secret guard of scripts/check.sh. SOURCED by check.sh (and by its self-test); it needs `mark` (check.sh's) and git. Bash builtins and git only.
#
# THE RULE (the coordinator): the guard must never print a secret or a path; this is about MISTAKES, not an adversary. So nothing the scan reads can reach the output: git's file names, its lines and its
# messages are read by the shell itself, counted and thrown away; the output is a number and one of three fixed sentences. (Not in scope: someone who can already edit this file, set BASH_ENV
# or a DEBUG trap, or put another `git` first on the PATH.)
#
# secret_scan  <pattern> <pathspec...>   runs in a SUBSHELL (`$( ... )`): `set +x` and `exec 2>/dev/null` come first, so no trace line and no message of bash or git can leave it. It prints ONE word:
#                                        clean | found:<n> | failed. It makes no temp file, no process substitution and uses no tr/wc/head/sed: three plain runs of the same `git grep`, each read through a
#                                        command substitution that ends in `X<git's status>`. A substitution that could not run, died half-way, or whose git failed silently has no such ending, or the wrong status: that is `failed`, never "nothing found".
# secret_guard <pattern> <pathspec...>   the caller: validates that word and prints one fixed sentence (and the count), then `mark`s the step. It always returns 0: a finding is a `mark`, never an
#                                        error exit (check.sh runs under `set -e`; a failing guard must still end in CHECK FAILED).
# The pass is exactly: git's own status 1 in run (1), run (2) complete with NOTHING on git's error stream and the same status, run (3) complete with the same status and no name, and the three agreeing.
# The count: run (3) uses `-l` (no `-z`): git writes one line per file and QUOTES a name that holds a newline or another unusual character, so a file is one line and the count is exact; even if a name
# could span lines only the difference n > 0 versus n = 0 and its agreement with run (1) decide the verdict, so an over-count could not turn a finding into a pass.

secret_scan() {
  set +x
  exec 2>/dev/null
  local pattern=${1:-} rc=0 err="" names="" lines="" newlines="" n=0
  shift
  [[ -n $pattern ]] || { echo failed; return 0; }
  # (1) git's own verdict: 0 a match, 1 none, anything else an error. Nothing is derived from output.
  git grep --untracked -qE "$pattern" -- "$@" >/dev/null || rc=$?
  # (2) did git say ANYTHING on its error stream (an unreadable file, a warning)? The text is kept only to test that it is exactly empty, never shown. The substitution ends in `X<git's status>`: that
  # proves it ran to its end AND shows git's own status, which must be the one of run (1) (a run that failed silently, was killed or never started cannot pass).
  err=$(git grep --untracked -qE "$pattern" -- "$@" 2>&1 >/dev/null; printf 'X%s' "$?") || { echo failed; return 0; }
  [[ $err == "X$rc" ]] || { echo failed; return 0; }
  # (3) the file names, one per line, counted and never shown (same ending; a list that does not end in a newline was cut short).
  names=$(git grep --untracked -lE "$pattern" -- "$@" 2>/dev/null; printf 'X%s' "$?") || { echo failed; return 0; }
  [[ $names == *X* && ${names##*X} == "$rc" ]] || { echo failed; return 0; }
  lines=${names%X*}
  [[ -z $lines || $lines == *$'\n' ]] || { echo failed; return 0; }
  newlines=${lines//[!$'\n']/}
  n=${#newlines}
  if [[ $rc -eq 1 && $n -eq 0 ]]; then
    echo clean
  elif [[ $rc -eq 0 && $n -gt 0 ]]; then
    echo "found:$n"
  else
    echo failed # git failed, or the runs disagree (a file changed between them): never taken for "no findings"
  fi
  return 0
}

secret_guard() {
  local out="" rc=0 n=""
  if [[ -z ${1:-} ]]; then
    echo "secrets: the pattern could not be built (scripts/secret_pattern.py): nothing was scanned"
    mark "secrets: no pattern"
    return 0
  fi
  { out=$(secret_scan "$@") || rc=$?; } 2>/dev/null # the group's stderr is /dev/null: if the scan's subshell is killed, THIS shell would otherwise print "line N: PID Killed" with the script path
  if [[ $rc -eq 0 && $out == clean ]]; then
    return 0
  elif [[ $rc -eq 0 && $out =~ ^found:([1-9][0-9]*)$ ]]; then
    n=${BASH_REMATCH[1]}
    echo "secrets: $n file(s) hold something that looks like a secret. No file name or line is shown here. To list them, run this on your own terminal:"
    echo "  git grep --untracked -lE \"\$(python3 scripts/secret_pattern.py)\" -- . ':!scripts/check.sh' ':!apps/web/package-lock.json' ':!services/api/uv.lock'"
    mark "secrets"
  else
    echo "secrets: the scan could not be done (git or the pattern builder reported a problem; nothing is shown here)"
    mark "secrets: the scan failed"
  fi
  return 0
}
