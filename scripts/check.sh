#!/usr/bin/env bash
# The check: lint, typecheck, the web build and the repo-wide guards. Exit 1 if any step failed; exit 3 and CHECK NOT COMPLETE if none failed but a step could not run: that is not green.
#
# "A fresh start" (the owner, 6/10): every test was removed from the repo and tests come back from zero under new rules.
# The test steps are the API's in-memory pytest set (services/api/tests, 10, 8, 4 or 3 xdist workers, whole files per worker: CL-635, CL-680, CL-923) and the web's vitest (CL-328); there is no
# Playwright or smoke step.
#
# Usage: scripts/check.sh
#   The old flags (--fast, --light, --with-e2e, --scope <x>, --print-scope) are accepted and ignored, so existing
#   callers (the nightly timer, builders' habits) keep working: every call runs the same steps.
# Steps: web install (only when node_modules is stale), web lint (oxlint), web typecheck (tsc), web build (vite), web unit tests (vitest);
#   the plugin import guard (CL-261); the npm install-script list (CL-597); api sync, lint (ruff, plugins/ too), typecheck (mypy strict, plugins/*/plugin.py too); clients py_compile; bash -n on scripts/*.sh and scripts/lead/*.sh;
#   /bin/bash syntax and sidecar kind markers of the desktop scripts; the guards (secrets,
#   hex colours, pinned base images, the design-files mirror).
# Env: UV, CHL_API_TEST_WORKERS (optional: the API test workers, a positive integer). Temp files go to .tmp/ of this checkout (never /tmp), wiped at the start and after a green run.
set -euo pipefail
# CL-628: the check is not meant to be traced: `bash -x scripts/check.sh` would print the expanded checkout and temp paths of its own statements. `set +x` first (the line itself carries no path).
set +x
# A dedicated trace descriptor inherited from the caller must not carry the self-tests' probe paths (CL-627). It is reset only when it is not 1 or 2: `unset` would CLOSE the caller's stdout or stderr.
case ${BASH_XTRACEFD-} in 1 | 2 | '') ;; *) unset BASH_XTRACEFD ;; esac
cd "$(dirname "$0")/.."

UV=${UV:-uv}
API=services/api
WEB=apps/web
while [ $# -gt 0 ]; do
  case "$1" in
    --fast | --light | --with-e2e | --print-scope | --scope=*) shift ;;
    --scope) shift; [ $# -gt 0 ] && shift ;;
    -h | --help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "check.sh: unknown argument: $1" >&2; exit 2 ;;
  esac
done
t_start=$(date +%s)
GATE_TMP=$PWD/.tmp
{ rm -rf -- "$GATE_TMP"; } 2>/dev/null || true # CL-627: no tool diagnostic (it names a path) from the temp folder itself; a leftover only makes a guarded mkdir below fail with its fixed sentence
{ mkdir -p "$GATE_TMP"; } 2>/dev/null || { echo "the check's temp folder could not be made"; printf '\n\033[31mCHECK FAILED\033[0m\n'; exit 1; }
export TMPDIR=$GATE_TMP UV

step() { printf '\n\033[1m== %s\033[0m\n' "$1"; }
# CL-627: the record of failed steps is a FIXED file under TMPDIR, made with a guarded command, and `mark` never ends the script or prints a diagnostic: when the write fails it sets mark_lost, which the summary counts as a failure
failed_file=$TMPDIR/check-failed
mark_lost=0
{ : >"$failed_file"; } 2>/dev/null || mark_lost=1
mark() { { printf '%s\n' "$1" >>"$failed_file"; } 2>/dev/null || mark_lost=1; }
# CL-627: the older self-tests (hex/secret, plugins, desktop-shell mods, nginx) work like the secret guard's (CL-610.20): the check must never print a secret or a path (mistakes, not an adversary).
# Each runs as a function on a FIXED folder under the run's TMPDIR that the function makes itself with a guarded mkdir, and returns a code (0 = fine, 10 = it could not run, 11 and up = the case that was not caught);
# the call is { ( fn <folder> ) >/dev/null || rc=$?; } 2>/dev/null, so a failing command or a killed subshell says nothing (no path, no "line N: PID Killed") and `set -e` cannot end the check. Only the fixed sentences of say_fail come out.
say_fail() { echo "guard self-test failed: $1"; mark "$2"; }
run() { local name=$1; shift; step "$name"; "$@" || mark "$name"; }
# A step that compares with something only a setting can name. Exit 3 of its script = without the setting there is nothing to compare with: not good and not failed, so it is kept by name and
# the check ends as CHECK NOT COMPLETE. Every other exit is as for `run`. The names are kept in this shell, not in a file: nothing a step does can lose them.
not_run=
run_compared() {
  local name=$1 rc=0; shift; step "$name"; "$@" || rc=$?
  case $rc in 0) ;; 3) not_run+="  - $name"$'\n' ;; *) mark "$name" ;; esac
}
# Said at the start, before the long steps: which setting is missing here, and what that means. The scripts themselves decide; their lines come at their own step.
missing_setting() {
  local setting=$1 meaning=$2 rc=0; shift 2; "$@" >/dev/null 2>&1 || rc=$?
  [ "$rc" -ne 3 ] || printf '\033[33mMISSING SETTING\033[0m: %s is not set. %s That step will stand as NOT RUN, and this check cannot end green.\n' "$setting" "$meaning"
}
missing_setting PLUGIN_API_BASE "The plugin API cannot be compared with its last release: develop does not give that release here (name the commit that holds it)." python3 -I scripts/check_plugin_api_compat.py
missing_setting CHL_BASELINE_ADDITIONS_WORDED_FILE "This branch adds lines to a list that may only shrink, or removes lines from one that must stay, and only the word of the coordinator allows that." python3 scripts/check_baseline_growth.py

# -- web --------------------------------------------------------------------------------------
# npm ci only when the installed tree is not the lockfile's (it takes the longest of the web steps)
if [ ! -f "$WEB/node_modules/.package-lock.json" ] || [ "$WEB/package-lock.json" -nt "$WEB/node_modules/.package-lock.json" ] \
  || [ "$WEB/package.json" -nt "$WEB/node_modules/.package-lock.json" ]; then
  run "web: install" bash -c "cd $WEB && npm ci --ignore-scripts"  # CL-597: no install script runs (scripts/npm-install-scripts.txt)
else
  step "web: install"; echo "skipped: node_modules is current with package-lock.json"
fi
run "web: lint (oxlint)" bash -c "cd $WEB && npm run lint"
run "web: typecheck (tsc)" bash -c "cd $WEB && npm run typecheck"
run "web: build (vite)" bash -c "cd $WEB && npm run build"
# CL-328: the web unit tests that exist (setupRules, leadFacts, ...): vitest, in memory, one step
run "web: unit tests (vitest)" bash -c "cd $WEB && npm run test:unit"

# -- api and clients --------------------------------------------------------------------------
run "api: sync" bash -c "cd $API && $UV sync --locked --extra dev --quiet"  # --locked: lock must match pyproject
run "api: lint (ruff)" bash -c "cd $API && $UV run ruff check . ../../plugins && $UV run ruff format --check . ../../plugins"  # plugins/ruff.toml: the API's rules for a plugin's Python (CL-273)
run "api: typecheck (mypy strict)" bash -c "cd $API && $UV run mypy src"
run "what an older Python reads uses nothing newer (scripts/check_older_python.py)" bash -c "cd $API && $UV run python ../../scripts/check_older_python.py"
# CL-273: the Python of every plugin, one file per run (two files called plugin.py clash in one mypy run). Strict, except the decorators: `register(ctx: Any)`
# is the plugin contract (a plugin imports no server module for it), so `@ctx.router.get(...)` is untyped by design.
run "plugins: typecheck (mypy strict, untyped decorators allowed)" bash -c "cd $API && UV=$UV bash ../../scripts/typecheck_plugins.sh"  # a package with sibling modules is checked as a package (CL-859 W3d)
# the tests (the owner, 6/10: few, in memory, under 30 s; one per bug he saw on prod): none yet outside services/api/tests. CL-635 (the coordinator): pytest-xdist workers, one
# test FILE at a time per worker (`--dist loadfile`, so a module's shared fixtures live in one process). The nightly's serial reversed and seeded runs are separate
# (`pytest -p no:xdist` run directly, not through this script): they catch the order bugs that parallel workers can hide.
# The worker count (CL-680, CL-923) comes from what the machine has when the tests start: from 16 real cores up 10 workers with 20 GB of memory available and 8 with 10 GB, else 4, and 3 below 6 threads (`nproc`).
# Quiet medians on 16 real cores (32 threads): 48 s with 4 and 28 s with 8. On a 4-vCPU CI runner 4 workers were slower than 3 (79 s against 69 s). Threads are not
# cores: 8 cores with 16 threads were never measured, so they keep 4. What cannot be read (macOS has no lscpu and no /proc) also gives 4. One line says how many it became and why.
# 10 workers (26/12, 12,506 tests, the same 16 cores, means of three in turn): 25.7 s against 30.3 s with 8, and at most 6.9 GiB of memory against 6.1 GiB. Two runs at once: the 10 beside an 8 took 33.1 s,
# 8 beside 8 took 36.1 s; the 8 beside a 10 took 38.2 s, so the neighbour pays about 2 s (5 s in the busiest turn). Two runs of 10 at once were not measured. Why 20 GB: 10 for the check
# itself and 10 that stay free for what runs beside it. A memory limit around the check is not read here: give 10 workers a limit of 10 GB, not 8.
# The only override is CHL_API_TEST_WORKERS: unset by default, a positive integer only (anything else fails the step), and named in the step when used.
# Never read from PYTEST_WORKERS (ekinsol-gate-slot exports 5 for its heavy pool: 6 slots x 5 workers is too much memory) and never `-n auto`.
# pytest's reasons for its skips are always shown: the end of this script reads whether the box test was one of them (CL-857).
is_private_copy() { [ -f scripts/lead/merge.sh ]; }
pytest_report=-rfEs
# Keep the glob and git scans unchanged. Only report omissions in the public copy.
report_public_skip() {
  if ! is_private_copy && [ ! -e "$1" ]; then
    echo "skipped $2 because the public copy omits $1"
  fi
}
# choose_api_workers THREADS REAL_CORES AVAILABLE_KB: sets api_workers and api_workers_why. What is not a plain number counts as not known. scripts/test_check_workers.py tries it with made-up numbers.
choose_api_workers() {
  local threads=$1 cores=$2 available=$3 gb
  case $threads in '' | 0* | *[!0-9]*) threads=0 ;; esac
  case $cores in '' | 0* | *[!0-9]*) cores=0 ;; esac
  case $available in '' | 0* | *[!0-9]*) available=0 ;; esac
  gb="$((available / 1048576)).$((available % 1048576 * 10 / 1048576)) GB of memory available"
  api_workers=4
  if [ "$threads" -lt 6 ]; then
    api_workers=3 api_workers_why="fewer than 6 threads"
  elif [ "$cores" -eq 0 ]; then
    api_workers_why="the number of real cores could not be read"
  elif [ "$cores" -lt 16 ]; then
    api_workers_why="$cores real cores; 8 workers need 16"
  elif [ "$threads" -lt 16 ]; then
    api_workers_why="only $threads threads are for this run; 8 workers need 16"
  elif [ "$available" -eq 0 ]; then
    api_workers_why="the available memory could not be read"
  elif [ "$available" -lt 10485760 ]; then
    api_workers_why="$gb; 8 workers need 10"
  elif [ "$available" -lt 20971520 ]; then
    api_workers=8 api_workers_why="$cores real cores, $gb; 10 workers need 20"
  else
    api_workers=10 api_workers_why="$cores real cores, $gb"
  fi
}
api_threads=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null) || api_threads=
api_real_cores=$({ lscpu -p=Core,Socket | grep -v '^#' | sort -u | wc -l | tr -d ' '; } 2>/dev/null) || api_real_cores=
api_available=$(awk '/^MemAvailable:/ { print $2 }' /proc/meminfo 2>/dev/null) || api_available=
choose_api_workers "$api_threads" "$api_real_cores" "$api_available"
api_workers_ok=1
if [ -n "${CHL_API_TEST_WORKERS+set}" ]; then
  case $CHL_API_TEST_WORKERS in
    '' | 0* | *[!0-9]*) api_workers_ok=0 ;;
    *) api_workers=$CHL_API_TEST_WORKERS api_workers_why="CHL_API_TEST_WORKERS is set" ;;
  esac
fi
# CL-923: pytest's output is also kept in a file, for the time line at the end. pipefail: the step still fails when pytest does.
api_out=$TMPDIR/api-tests.out
if [ "$api_workers_ok" -eq 1 ]; then
  echo "API test workers: $api_workers ($api_workers_why)"
  run "api: tests (in memory, $api_workers workers, loadfile)" bash -c "set -o pipefail; cd $API && $UV run pytest -q $pytest_report -p no:cacheprovider -o write_journal_strict=full -o \"write_sites_seen=\$TMPDIR/write-sites-seen.json\" -n $api_workers --dist loadfile tests | tee \"\$TMPDIR/api-tests.out\""
else
  step "api: tests (in memory, loadfile)"
  echo "refused: CHL_API_TEST_WORKERS must be a positive integer (unset it to let the check choose)"
  mark "api: tests (CHL_API_TEST_WORKERS is not a positive integer)"
fi
# CL-610.7: every GENERATED file goes through one step: its generator renders it again and `gen_lib.emit` diffs that with the committed file (a short diff and the
# command that fixes it). CL-592.2: the web's mirror of the server contracts (types.generated.ts); a contract changed without regenerating is
# red here. CL-592.1: docs/route-access.txt, the one reviewed picture of who may reach which route (a changed line is a changed door). The design system's files
# (synced to the artifact) and the app's copies must not drift: change both, in one commit. The three JSON Schema files of docs/ are the server's own models (an integrator reads them as the contract). A new generated file is one more line in this list.
while IFS='|' read -r gen what; do
  run "generated: $what (scripts/$gen.py --check)" bash -c "cd $API && $UV run python ../../scripts/$gen.py --check" </dev/null  # stdin is the list below: no generator may read it
done <<'GENERATORS'
gen_types_ts|contracts: types.generated.ts is current
gen_route_access|access: docs/route-access.txt is current
gen_design_mirror|design: design/{tokens,kit}.css are byte-identical to apps/web/src/styles/
gen_schemas|schemas: docs/host-report.schema.json, docs/team.schema.json and docs/team-inputs.schema.json are what the models give
gen_plugin_docs|plugin docs: docs/plugin-api/ is what the hook API and the manifest model give, and holds only public text
GENERATORS
# A built-in plugin whose files changed without its hash is left out or stops the start. Many tests then turn red; this line names the cause.
run "built-in plugins: plugins/bundled.json holds the hash of every package as it is now (scripts/bundled_inventory.py --check)" bash -c "cd $API && $UV run python ../../scripts/bundled_inventory.py --check"
# CL-864 G3: the plugin API keeps the owner's promise (CL-852 Q1): additions only within one major version, a removal only after a
# deprecation that shipped in a full release; compared with the committed baseline of the last release (docs/plugin-api/released/).
# It runs only when the plugin docs step above passed (its patterns and ledger cleared every published text of the folder) and the record
# of failed steps can be trusted; otherwise it is not run and counts as failed. Its own lines never hold a text of the files either.
docs_step_rc=0
grep -qF 'scripts/gen_plugin_docs.py --check' "$failed_file" 2>/dev/null || docs_step_rc=$?  # 1 = not failed; 0 = failed, 2 = unreadable
if [ "$mark_lost" -eq 0 ] && [ "$docs_step_rc" -eq 1 ]; then
  run_compared "plugin API: 2.x promise against the released baseline (scripts/check_plugin_api_compat.py)" python3 -I scripts/check_plugin_api_compat.py
else
  step "plugin API: 2.x promise against the released baseline (scripts/check_plugin_api_compat.py)"
  echo "not run: the plugin docs step above did not pass, so the folder's text is not cleared to be compared or printed"
  mark "plugin API: 2.x promise (not run: the plugin docs step did not pass)"
fi
# Every compose file is read as YAML (7/10: an unquoted value with ": " in compose.mac.yaml stopped every Mac install, and nothing here
# parsed it; docker is not needed for this, only the YAML reader the API already has).
report_public_skip compose.omarchy.yaml "overlay YAML validation"
run "compose: every compose*.yaml is valid YAML" bash -c "cd $API && $UV run python -c 'import sys, yaml, pathlib; bad = 0
for f in sorted(pathlib.Path(\"../..\").glob(\"compose*.yaml\")):
    try:
        yaml.safe_load(f.read_text())
    except yaml.YAMLError as exc:
        bad = 1; print(f.name + \": \" + str(exc).splitlines()[0])
sys.exit(bad)'"

step "clients: py_compile"
shopt -s nullglob
py_files=(clients/*.py)
[ -f scripts/postman-watch ] && py_files+=(scripts/postman-watch)
if [ ${#py_files[@]} -gt 0 ]; then
  python3 -c 'import os, sys, tempfile, py_compile
out = tempfile.mkdtemp()  # Python 3.14 refuses cfile=/dev/null; compile into a throwaway dir
for f in sys.argv[1:]:
    py_compile.compile(f, cfile=os.path.join(out, os.path.basename(f) + "c"), doraise=True)' "${py_files[@]}" || mark "clients: py_compile"
fi
shopt -u nullglob

step "bash -n: scripts/*.sh and scripts/lead/*.sh syntax"
for path in scripts/lead/ scripts/accept-{bootstrap,bootstrap-card,bootstrap-mac,make-release,make-update-releases,owner,update}.sh \
  scripts/{bootstrap,install-smoke,make-release-assets,prove-app-update-tools,prove-release-shape,publish-app-update,publish-release}.sh; do
  report_public_skip "$path" "shell syntax check"
done
for f in scripts/*.sh scripts/lead/*.sh; do
    [ -e "$f" ] || continue
    bash -n "$f" || mark "bash -n $f"
done

# CL-894: use the system /bin/bash on both macOS (3.2) and Linux, independent of PATH.
# Only case labels reach descriptor 3. Tool diagnostics and refusal messages contain probe paths.
desktop_script_check() (
  local probe
  probe=$(mktemp -d "$TMPDIR/desktop-scripts.XXXXXXXX") || { echo "desktop probe: setup" >&3; return 1; }
  export TMPDIR=$probe
  env -i PATH=/usr/bin:/bin TMPDIR="$probe" /bin/bash --noprofile --norc -s <<'DESKTOP_CHECK'
set -euo pipefail
shopt -s dotglob
label="desktop probe: setup"
trap 'if [ "$?" -ne 0 ]; then printf "%s\n" "$label" >&3; fi' EXIT
for script in apps/desktop/scripts/*.sh; do
  label="bash -n: ${script##*/}"
  /bin/bash -n "$script"
done

# CL-447: exercise the real app build guard alone on disposable sidecar folders.
label="marker: setup"
mkdir "$TMPDIR/lab" "$TMPDIR/missing" "$TMPDIR/release" "$TMPDIR/link"
printf '%s\n' lab >"$TMPDIR/lab/sidecar-kind"
printf '%s\n' release >"$TMPDIR/release/sidecar-kind"
ln -s "$TMPDIR/release/sidecar-kind" "$TMPDIR/link/sidecar-kind"
check_marker() {
  local status=0 message
  label="marker: $1/$2"
  message=$(. apps/desktop/scripts/sidecar-kind.sh && sidecar_kind_refusal "$TMPDIR/$1" "$2") || status=$?
  [ "$status" -eq "$3" ] || return 1
  if [ "$#" -eq 4 ]; then
    case "$4" in
      '') [ -z "$message" ] ;;
      *) [[ "$message" == *"$4"* && "$message" != *$'\n'* ]] ;;
    esac
  fi
}
check_marker lab release 1 "built as kind 'lab', not release"
check_marker missing release 1 "no kind marker"
check_marker link release 1
check_marker release release 0 ""
check_marker lab lab 0
check_marker missing lab 0
DESKTOP_CHECK
) 3>&2 >/dev/null 2>&1
run "desktop scripts: /bin/bash syntax and sidecar kind markers" desktop_script_check

run "source install: configuration, recovery and resumable install" python3 -m unittest discover -s scripts -p 'test_source_*.py'
# CL-821: macOS's default shell is zsh, where an unquoted `--proto =https` is a missing command and the pipe still exits 0. zsh is required: no zsh = a failed step, never a skip.
run "doc commands: every copyable curl line of README.md and docs/ runs under zsh with a fake curl (scripts/check_doc_commands.py, CL-821)" python3 -I scripts/check_doc_commands.py
run "doc commands: the check's own cases (scripts/test_doc_commands.py)" python3 -m unittest discover -s scripts -p test_doc_commands.py
run "sensitive paths: scripts/sensitive-paths.txt is there, not empty, and every line is a valid pattern (scripts/sensitive-paths.sh --check, CL-678)" bash scripts/sensitive-paths.sh --check
run "npm install scripts: every apps/web/package-lock.json entry with an install script is on scripts/npm-install-scripts.txt with its reason, and its built-in cases pass (CL-597)" python3 -I scripts/check_install_scripts.py
run "image inputs: compose.yaml, the Dockerfiles and .dockerignore hold only forms scripts/image_inputs.py judges, and its built-in cases pass (--check, CL-608)" python3 -I scripts/image_inputs.py --check
# This check builds the pages in a whole checkout and never builds the image: a file that the image does not get is only seen here.
run "web image: infra/web.Dockerfile copies every file that the imports of apps/web and plugins read (scripts/check_web_image.py, CL-968)" python3 -I scripts/check_web_image.py
run "web image: the check's own cases (scripts/test_check_web_image.py)" python3 -m unittest discover -s scripts -p test_check_web_image.py

# -- repo-wide guards -------------------------------------------------------------------------
# git grep exits 0 = match (a violation), 1 = no match (clean), >=2 = the grep itself failed (a failure).
grep_guard() { # grep_guard <name> <message> <pattern> <pathspec...>
  local name=$1 msg=$2 pattern=$3 rc=0
  shift 3
  git grep --untracked -nE "$pattern" -- "$@" || rc=$?
  if [ "$rc" -eq 0 ]; then echo "$msg"; mark "$name"
  elif [ "$rc" -ne 1 ]; then echo "git grep failed (exit $rc)"; mark "$name (git grep error)"; fi
}
# CL-610.8: the pattern is built by scripts/secret_pattern.py; the product's own token prefixes come from the server's table (auth/token_shapes.py), so a new kind of token is known here too.
# There is no fallback pattern: when it cannot be built, SECRET_RE is empty and the secrets step below fails with one sentence and scans nothing.
SECRET_RE=$(python3 scripts/secret_pattern.py 2>/dev/null) || SECRET_RE=""
SECRET_PATHS=(. ':!scripts/check.sh' ':!apps/web/package-lock.json' ':!services/api/uv.lock')
HEX_PATHS=(':(glob)apps/web/src/**/*.css' ':(glob)apps/web/src/**/*.ts' ':(glob)apps/web/src/**/*.tsx'
  ':(glob)plugins/**/web/**' ':(glob)plugins/**/*.css'
  apps/web/index.html ':!apps/web/src/styles/tokens.css')

step "guards: self-test (a hex in src/probe.css, src/probe.ts and a secret are caught)"
hex_selftest() { # hex_selftest <probe dir>: 0, 10 (could not run) or 11 (a planted violation was not caught); prints nothing
  set +x
  local probe=$1 here=$PWD
  mkdir "$probe" || return 10
  cd "$probe" || return 10
  git init -q || return 10
  mkdir -p apps/web/src/nested || return 10
  echo 'a { color: #fff; }' >apps/web/src/probe.css || return 10
  echo 'export const c = "#ff00aa";' >apps/web/src/nested/probe.ts || return 10
  echo 'token=ghp_x' >leak.txt || return 10
  printf '// PR #239\n/* #239 */\n' >apps/web/src/nested/ok.ts || return 10  # comments: not a violation
  [ "$(python3 "$here/scripts/check_hex_colours.py" . "${HEX_PATHS[@]}" | wc -l)" -eq 2 ] || return 11
  git grep --untracked -qE "$SECRET_RE" -- . || return 11
}
hex_rc=0
{ ( hex_selftest "$TMPDIR/hex-selftest" ) >/dev/null || hex_rc=$?; } 2>/dev/null
case $hex_rc in
  0) ;;
  11) say_fail "a planted violation was not caught" "guards: self-test" ;;
  *) say_fail "it did not run through" "guards: self-test" ;;
esac

# CL-610.20: the secret guard (scripts/secret_guard.sh) prints NO file name, NO line and NO match, only a count and fixed sentences: the guard must never print a secret or a path (mistakes, not an adversary).
# Other steps that print (the hex colours, the newer-schema allowance, `grep_guard`) print lines of ordinary text, not secrets; they are left as they are.
# shellcheck source=scripts/secret_guard.sh
. scripts/secret_guard.sh

# The guard's own self-test, in a throwaway repo under .tmp/ (ignored by git, so the planted values are never scanned): the fake token is built at run time from the FIRST prefix of the pattern (the
# server's token table), so no complete token sits in any file. THE SELF-TEST NEVER PRINTS ANYTHING IT CAPTURED: it runs in a subshell with `set +x`, no inherited BASH_XTRACEFD and stderr on /dev/null,
# every statement that can fail is guarded (set -e must still reach CHECK FAILED), and a failed case is reported by its STATUS, mapped to a fixed name below. Cases: a clean tree passes silently; a token in
# a file and a token-shaped file NAME give the "found" sentence with no name and no value anywhere in the output, also in a `bash -x` run (its trace goes to BASH_XTRACEFD=3, which only this test reads);
# an unreadable file, a directory that is no repository, an empty pattern, and a git that fails silently or is killed in its second or its third run give "could not be done" / "no pattern", never "clean".
SECRET_SELFTEST_CASES=("the probe folder or a probe repository could not be made" "a clean tree did not pass silently" "a token in a file was not reported as found" "a token-shaped file name was not reported as found" "a bash -x run showed a value or a name, or did not report" "an unreadable file was not reported as could-not-be-done" "a directory that is no repository was not reported as could-not-be-done" "an empty pattern was not reported" "a git that fails silently in its second run did not end as could-not-be-done" "a git whose second run is killed did not end as could-not-be-done" "a git that fails silently in its third run did not end as could-not-be-done")
secret_selftest() { # secret_selftest <probe dir> <pattern>: returns 0, or 10 + the index of the case that went wrong; prints NOTHING
  set +x
  exec 2>/dev/null
  unset BASH_XTRACEFD
  local probe=$1 pattern=$2 prefix fake fragment=xxxxxxxxxxxxxxxxxxxx guard=$PWD/scripts/secret_guard.sh real_git out c
  [[ -n $pattern ]] || return 10
  prefix=${pattern#(}; prefix=${prefix%%\[*}
  [[ $prefix =~ ^[a-z]{2,8}_$ ]] || return 10
  fake=$prefix$(printf 'x%.0s' {1..45}) || return 10
  real_git=$(command -v git) || return 10
  safe() { [[ $1 != *"$fake"* && $1 != *"$fragment"* && $1 != *leak* && $1 != *locked* ]]; } # nothing of the planted value or name in the output
  run_guard() { ( mark() { echo "[marked: $1]"; }; cd "$1" && secret_guard "$2" . ); }
  mkdir "$probe" || return 10
  for c in clean token name unreadable norepo shim2 shim3 shimbin; do mkdir "$probe/$c" || return 10; done
  ( cd "$probe/clean" && git init -q && echo 'nothing here' >readme.txt ) || return 10
  ( cd "$probe/token" && git init -q && echo "token=$fake" >leak.txt ) || return 10
  ( cd "$probe/name" && git init -q && echo "token=$fake" >"$fake.txt" ) || return 10
  ( cd "$probe/unreadable" && git init -q && echo "token=$fake" >locked.txt && chmod 000 locked.txt ) || return 10
  ( cd "$probe/shim2" && git init -q && echo 'nothing here' >readme.txt && echo "x" >locked.txt && chmod 000 locked.txt ) || return 10
  ( cd "$probe/shim3" && git init -q && echo "token=$fake" >leak.txt ) || return 10
  # a git that FAILS in its N-th `git grep` (SHIM_MODE=die: exit 99 with no output at all; SHIM_MODE=kill: it kills its parent, the command substitution that reads it): the shim counts the runs in its own folder
  printf '#!/bin/sh\nn=$(cat "$SHIM_COUNT" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" >"$SHIM_COUNT"\nif [ "$n" = "$SHIM_AT" ]; then [ "$SHIM_MODE" = kill ] && kill -9 "$PPID"; exit 99; fi\nexec "$SHIM_REAL" "$@"\n' >"$probe/shimbin/git" || return 10
  chmod 755 "$probe/shimbin/git" || return 10
  out=$(run_guard "$probe/clean" "$pattern") || true
  [[ -z $out ]] || return 11
  out=$(run_guard "$probe/token" "$pattern") || true
  [[ $out == *"1 file(s) hold something"* && $out == *"[marked: secrets]"* ]] && safe "$out" || return 12
  out=$(run_guard "$probe/name" "$pattern") || true
  [[ $out == *"1 file(s) hold something"* && $out == *"[marked: secrets]"* ]] && safe "$out" || return 13
  # the trace of this bash -x run goes to descriptor 3, which is the substitution's own output: it is read into $out here and never printed
  out=$(cd "$probe/name" && BASH_XTRACEFD=3 bash -x -c 'set -euo pipefail; mark() { echo "[marked: $1]"; }; . "$0"; secret_guard "$1" .' "$guard" "$pattern" 3>&1 2>&1) || true
  [[ $out == *"1 file(s) hold something"* ]] && safe "$out" || return 14
  if [[ $(id -u) -ne 0 ]]; then # root can read a mode-000 file
    out=$(run_guard "$probe/unreadable" "$pattern") || true
    [[ $out == *"the scan could not be done"* && $out == *"[marked: secrets: the scan failed]"* ]] && safe "$out" || return 15
  fi
  out=$( ( mark() { echo "[marked: $1]"; }; cd "$probe/norepo" && GIT_CEILING_DIRECTORIES=$probe secret_guard "$pattern" . ) ) || true
  [[ $out == *"the scan could not be done"* ]] || return 16
  out=$(run_guard "$probe/clean" "") || true
  [[ $out == *"nothing was scanned"* && $out == *"[marked: secrets: no pattern]"* ]] || return 17
  # a failing run must END as could-not-be-done, never as clean. Run 2 (the error-stream run): the tree has an unreadable file git complains about, so "clean" is the wrong answer that a lost run 2 once gave.
  # Run 3 (the names run): a token is planted, so "clean" would again be wrong.
  shim() { # shim <repo> <run number> <die|kill>
    (cd "$probe/$1" && PATH=$probe/shimbin:$PATH SHIM_REAL=$real_git SHIM_COUNT=$probe/shimbin/count-$1-$3 SHIM_AT=$2 SHIM_MODE=$3 bash -c '. "$0"; mark() { echo "[marked: $1]"; }; secret_guard "$1" .' "$guard" "$pattern")
  }
  out=$(shim shim2 2 die) || true
  [[ $out == *"the scan could not be done"* && $out != *"clean"* ]] || return 18
  out=$(shim shim2 2 kill) || true
  [[ $out == *"the scan could not be done"* ]] || return 19
  out=$(shim shim3 3 die) || true
  [[ $out == *"the scan could not be done"* ]] || return 20
  return 0
}
step "guards: self-test of the secret guard (found and could-not-be-done are said, nothing is shown, also under bash -x)"
secret_probe=$TMPDIR/secret-selftest
secret_test_rc=0
{ ( secret_selftest "$secret_probe" "$SECRET_RE" ) || secret_test_rc=$?; } 2>/dev/null # stderr of the group on /dev/null: a killed self-test subshell must not make THIS shell print a "line N: PID Killed" diagnostic with the script path
if [[ $secret_test_rc -ne 0 ]]; then
  if [[ $secret_test_rc -ge 10 && $secret_test_rc -lt $((10 + ${#SECRET_SELFTEST_CASES[@]})) ]]; then
    echo "secret guard self-test failed: case ${SECRET_SELFTEST_CASES[$((secret_test_rc - 10))]}"
  else
    echo "secret guard self-test failed: it did not run through"
  fi
  mark "guards: secret guard self-test"
fi
if [[ $secret_probe == "$TMPDIR/secret-selftest" ]]; then # the folder this step made itself, under .tmp/
  chmod -R u+rwX -- "$secret_probe" 2>/dev/null || true # the unreadable probe file must be removable
  rm -rf -- "$secret_probe" 2>/dev/null || true
fi

step "secrets: no keys in the tree"
secret_guard "$SECRET_RE" "${SECRET_PATHS[@]}"

step "owner id: nothing keeps a copy of it, and the desktop-only flag is named only where it belongs (scripts/check_owner_id.py, CL-327/CL-328)"
python3 scripts/check_owner_id.py || mark "owner id: a captured copy or the flag in a wrong place"
owner_rc=0
{ python3 scripts/check_owner_id.py --self-test >/dev/null 2>&1 || owner_rc=$?; } 2>/dev/null # CL-627: no traceback, no killed-process diagnostic
[ "$owner_rc" -eq 0 ] || say_fail "a planted capture or flag use was not caught" "owner id: self-test"

step "newer-schema allowance: CHL_ALLOW_NEWER_SCHEMA is listed only in compose.omarchy.yaml, never in another compose file, an installer or the Mac scripts (CL-292)"
for path in install.sh scripts/install-smoke.sh infra/user/ infra/release-job/; do
  report_public_skip "$path" "schema allowance scan"
done
grep_guard "newer-schema allowance" "CHL_ALLOW_NEWER_SCHEMA is named where it must not be (only compose.omarchy.yaml passes it into a container)" \
  "CHL_ALLOW_NEWER_SCHEMA" ':(glob)compose*.yaml' ':!compose.omarchy.yaml' install.sh ':(glob)scripts/install*.sh' \
  ':(glob)infra/**' ':(glob).env*'

step "colours: no hex literals outside tokens.css (comments excepted: scripts/check_hex_colours.py)"
colours_rc=0
python3 scripts/check_hex_colours.py . "${HEX_PATHS[@]}" || colours_rc=$?
if [ "$colours_rc" -eq 1 ]; then echo "hex colour outside apps/web/src/styles/tokens.css (use the token variables)"; mark "colours"
elif [ "$colours_rc" -ne 0 ]; then echo "check_hex_colours.py failed (exit $colours_rc)"; mark "colours (tool error)"; fi

step "primitives: no class string a primitive owns is written by hand in a screen file, unless it is on the allowlist (scripts/check_primitive_classes.py, CL-664)"
primitives_rc=0
python3 scripts/check_primitive_classes.py . || primitives_rc=$?
if [ "$primitives_rc" -eq 1 ]; then mark "primitive classes"
elif [ "$primitives_rc" -ne 0 ]; then mark "primitive classes (tool error)"; fi

step "raw characters: no tracked source file holds a raw character that is not printable, tab and newline aside, unless it is on the list with a reason (scripts/check_raw_characters.py, CL-693)"
raw_rc=0
python3 scripts/check_raw_characters.py . || raw_rc=$?
if [ "$raw_rc" -eq 1 ]; then mark "raw characters"
elif [ "$raw_rc" -ne 0 ]; then mark "raw characters (tool error)"; fi

step "plugins: a plugin's web part imports only its own folder and @crewhub/plugin-sdk, and no plugin folder holds a symlink (scripts/check_plugin_imports.py)"
python3 scripts/check_plugin_imports.py . || mark "plugins: an import outside the plugin or a symlink"
plugin_selftest() { # plugin_selftest <probe dir>: a planted import out of the folder and a symlink are both caught; 0, 10 (could not run) or 11 (not caught); prints nothing
  set +x
  local probe=$1
  mkdir "$probe" || return 10
  mkdir -p "$probe/plugins/x/web" "$probe/apps/web/src" || return 10
  echo 'import { a } from "../../../apps/web/src/a";' >"$probe/plugins/x/web/bad.tsx" || return 10
  ln -s ../../apps "$probe/plugins/x/link" || return 10
  [ "$(python3 scripts/check_plugin_imports.py "$probe" | wc -l)" -eq 2 ] || return 11
}
plugin_rc=0
{ ( plugin_selftest "$TMPDIR/plugins-selftest" ) >/dev/null || plugin_rc=$?; } 2>/dev/null
case $plugin_rc in
  0) ;;
  11) say_fail "a planted plugin import or symlink was not caught" "plugins: self-test" ;;
  *) say_fail "it did not run through" "plugins: self-test" ;;
esac
step "desktop shell: every .rs file has its mod line, every mod line its file, and guards.rs SOURCES lists exactly the files (scripts/check_rust_mods.py, CL-360)"
python3 scripts/check_rust_mods.py || mark "desktop shell: a .rs file, a mod line or the SOURCES list does not match"
mods_tree() { # mods_tree <dir>: a matching tree (main.rs, a.rs, guards.rs); each case below gets its own, so nothing is removed between cases
  mkdir "$1" || return 1
  printf 'mod a;\n#[cfg(test)]\nmod guards;\nfn main() {}\n' >"$1/main.rs" || return 1
  printf '' >"$1/a.rs" || return 1
  printf 'const SOURCES: [(&str, &str); 2] = [\n    ("main.rs", include_str!("main.rs")),\n    ("a.rs", include_str!("a.rs")),\n];\n' >"$1/guards.rs" || return 1
}
mods_selftest() { # mods_selftest <probe dir>: a planted gap of each kind is caught, a matching tree passes; 0, 10 (could not run), 11 (clean tree refused), 12 (file), 13 (mod line), 14 (length); prints nothing
  set +x
  local probe=$1 rc out
  mkdir "$probe" || return 10
  mods_tree "$probe/clean" || return 10
  rc=0; python3 scripts/check_rust_mods.py "$probe/clean" >/dev/null || rc=$?
  [ "$rc" -eq 0 ] || return 11
  mods_tree "$probe/file" || return 10
  printf '' >"$probe/file/b.rs" || return 10  # a file with no mod line and not in SOURCES
  rc=0; out=$(python3 scripts/check_rust_mods.py "$probe/file") || rc=$?
  { [ "$rc" -ne 0 ] && printf '%s' "$out" | grep -q "b.rs: no .mod b;. line" && printf '%s' "$out" | grep -q "b.rs: not in guards.rs SOURCES"; } || return 12
  mods_tree "$probe/modline" || return 10
  printf 'mod a;\nmod ghost;\n' >"$probe/modline/main.rs" || return 10  # a mod line with no file
  rc=0; out=$(python3 scripts/check_rust_mods.py "$probe/modline") || rc=$?
  { [ "$rc" -ne 0 ] && printf '%s' "$out" | grep -q "mod ghost;. has no file ghost.rs"; } || return 13
  mods_tree "$probe/length" || return 10
  printf 'mod a;\n#[cfg(test)]\nmod guards;\n' >"$probe/length/main.rs" || return 10
  sed -i.bak 's/; 2\]/; 3]/' "$probe/length/guards.rs" || return 10  # a wrong declared length
  rc=0; out=$(python3 scripts/check_rust_mods.py "$probe/length") || rc=$?
  { [ "$rc" -ne 0 ] && printf '%s' "$out" | grep -q "declared with length 3 but lists 2"; } || return 14
}
mods_rc=0
{ ( mods_selftest "$TMPDIR/mods-selftest" ) >/dev/null || mods_rc=$?; } 2>/dev/null
case $mods_rc in
  0) ;;
  11) say_fail "a matching tree was refused" "desktop shell: self-test (clean)" ;;
  12) say_fail "a planted file without mod line or SOURCES entry was not caught" "desktop shell: self-test (file)" ;;
  13) say_fail "a planted mod line without a file was not caught" "desktop shell: self-test (mod line)" ;;
  14) say_fail "a wrong SOURCES length was not caught" "desktop shell: self-test (length)" ;;
  *) say_fail "it did not run through" "desktop shell: self-test (did not run)" ;;
esac

run "write road: GOVERNED_TABLES, WRITE_INVENTORY and their bites (scripts/check_write_inventory.py)" bash -c "cd $API && $UV run python ../../scripts/check_write_inventory.py"
run "role readers: only the listed places read the project roles (scripts/check_role_readers.py)" python3 scripts/check_role_readers.py
run "standing writers: every place that changes a lead, a member or an account's standing is listed (scripts/check_standing_writers.py)" python3 scripts/check_standing_writers.py
run "write sites: every governed write site, and every road on the list, is reached by the API test run (scripts/check_write_sites.py, CL-853 B2b, CL-916)" bash -c "cd $API && $UV run python ../../scripts/check_write_sites.py \"\$TMPDIR/write-sites-seen.json\""
run_compared "write baselines only shrink, and the roads that must be reached only grow, against the merge base of origin/develop (scripts/check_baseline_growth.py, CL-853 B1, CL-916)" python3 scripts/check_baseline_growth.py
run "how many API test workers, and the limit of their time" python3 -m unittest discover -s scripts -p test_check_workers.py
run "migration review: inventory and classifier cases" python3 -m unittest discover -s scripts -p test_check_migrations.py
run "migration review: new core and plugin SQL against origin/develop (CL-893)" python3 scripts/check_migrations.py

step "skills: each skill's served text is the reviewed text (scripts/check_skills.py)"
python3 scripts/check_skills.py . || mark "skills: a skill text and its REVIEWED record disagree"

# CL-491 slice A2: the maintainers' PRIVATE word list (names, the production host, its tailnet and folders) is never in the
# repository; the guard reads it from one fixed place (~/.config/crewhub-loops/private-words.txt, a link to the maintainers'
# file) and prints a find as the path and the line number ONLY, never the word or the line. No list there: one "skipped" line.
# REPORT mode for now (nothing is refused), and here ONE count line (`--summary`); a person who wants the places runs
# `python3 scripts/check_private_words.py --all`. `--enforce` comes when A2's rewrites have brought the report to 0.
step "private words: self-test (words made at run time are found by path and line only and never printed; a word across folders, absent, dangling, unreachable, unreadable, marked, non-ASCII and short-entry lists)"
python3 -I scripts/check_private_words.py --self-test || mark "private words: the self-test failed"
step "private words: no tracked file holds a word of the private list (scripts/check_private_words.py, CL-491; REPORT mode: one count line, nothing is refused yet)"
python3 -I scripts/check_private_words.py --summary . || mark "private words: the list could not be read, or the guard failed"
# CL-491 road 1: the release scan (scripts/scan-release.sh, run by the deploy lead on the tarball to be published) is proven here
# on tarballs it makes at run time; the guard's own self-test above covers its release mode.
step "release scan: self-test (the full result line through a linked temporary root, finds in the built web and in a binary file, a sha256 that differs, a name SHA256SUMS does not list or lists twice, a missing signature and one made for another SHA256SUMS (a bound stand-in, and the real minisign with a throwaway key when it is installed), a link and an odd member refused, a damaged tarball, a file name with a word, no list, an empty list, every temporary folder removed)"
python3 -I -B scripts/scan_release.py --self-test || mark "release scan: the self-test failed"

step "nginx: the access-log format uses only variables that cannot carry a secret or personal text (scripts/check_nginx_log.py)"
python3 scripts/check_nginx_log.py || mark "nginx: the log format logs a query string or another risky variable"
nginx_selftest() { # nginx_selftest <probe dir>: a planted $args in the format is caught; 0, 10 (could not run) or 11 (not caught); prints nothing
  set +x
  local probe=$1
  mkdir "$probe" || return 10
  printf 'log_format x '"'"'$remote_addr $args'"'"';\n' >"$probe/nginx.conf" || return 10
  [ "$(python3 scripts/check_nginx_log.py "$probe/nginx.conf" | wc -l)" -eq 1 ] || return 11
}
nginx_rc=0
{ ( nginx_selftest "$TMPDIR/nginx-selftest" ) >/dev/null || nginx_rc=$?; } 2>/dev/null
case $nginx_rc in
  0) ;;
  11) say_fail "a planted \$args in a log_format was not caught" "nginx: self-test" ;;
  *) say_fail "it did not run through" "nginx: self-test" ;;
esac

step "error codes: every code the API source raises as a literal is a key of STATUS_BY_CODE (scripts/check_error_codes.py, CL-592.8)"
python3 scripts/check_error_codes.py || mark "error codes: a code raised in the source is not in STATUS_BY_CODE"

step "release key: bootstrap.sh and docs/install.md carry exactly signing/minisign.pub (scripts/check_release_key.py, CL-536)"
python3 scripts/check_release_key.py || mark "release key: a copy of the release public key differs from signing/minisign.pub"

step "release roots: every top-level name of the tree is in the installer's closed list (scripts/check_release_members.py --tree, CL-536)"
python3 scripts/check_release_members.py --tree || mark "release roots: a top-level name is not in ALLOWED_ROOTS of install.sh"
step "release set: scripts/release-set.txt holds every REQUIRED member and every path the host programs name in an installed release, inside ALLOWED_ROOTS, each line covering a tracked file (scripts/check_release_members.py --set, CL-491 road 1)"
python3 scripts/check_release_members.py --set || mark "release set: scripts/release-set.txt misses a path an install needs, or a line is wrong"

step "paths: no two tracked paths (or paths a release adds) that differ only in case (a case-insensitive disk cannot hold both)"
python3 scripts/check_case_clash.py || mark "paths: two paths differ only in case"
# the guard catches what it is for: a file beside a folder of another case (the old RELEASE / release/), and passes the layout it asks for
clash_rc=0
{ python3 - >/dev/null 2>&1 <<'PY' || clash_rc=$?
import sys
sys.path.insert(0, "scripts")
import check_case_clash as c
assert c.clashes(["RELEASE", "release/minisign.pub"]) and c.clashes(["a/Park.ts", "a/park.ts"])
assert not c.clashes(["RELEASE", "signing/minisign.pub", "signing/RELEASE-ALLOWED"])
PY
} 2>/dev/null # CL-627: no traceback, no killed-process diagnostic
[ "$clash_rc" -eq 0 ] || say_fail "a planted case clash was not caught" "paths: self-test"

step "images: every base image in infra/*Dockerfile* is pinned by digest"
report_public_skip infra/release-job/Dockerfile "release job base image pin check"
python3 scripts/check_dockerfile_pins.py || mark "images: a base image is not pinned by digest"

printf '\ndone in %ss (tests: only the in-memory API set, a fresh start 6/10)\n' "$(( $(date +%s) - t_start ))"
# CL-923: how long the API tests took, by pytest's own count, beside the project's limit. A warning only: it never makes the check red. The limit is judged with the check's own
# choice of 4, 8 or 10 workers; with another count, or in CI (a slower machine), the line gives the numbers alone.
api_limit=30
api_line=$({ grep -oE '[0-9]+ passed.* in [0-9]+(\.[0-9]+)?s' "$api_out" | tail -n 1; } 2>/dev/null) || api_line=
api_count=${api_line%% passed*}
api_time=${api_line##* in }
api_time=${api_time%%s*}
if [ -z "$api_line" ]; then
  echo "API tests: the time could not be read"
elif { [ "$api_workers" != 4 ] && [ "$api_workers" != 8 ] && [ "$api_workers" != 10 ]; } || [ -n "${CHL_API_TEST_WORKERS+set}" ] || [ -n "${CI:-}" ]; then
  echo "API tests: $api_count passed in $api_time s with $api_workers workers (the limit of $api_limit s is for the check's own 4, 8 or 10 workers outside CI)"
elif [ "${api_time%%.*}" -ge "$api_limit" ]; then
  printf '\033[33mWARNING\033[0m: API tests: %s passed in %s s; the limit is under %s s. Other work on this machine also makes them slower. This does not fail the check.\n' "$api_count" "$api_time" "$api_limit"
else
  echo "API tests: $api_count passed in $api_time s (limit $api_limit s)"
fi
# CL-857: the one test that shows that the box of `crewhub intake advise` is closed needs bubblewrap and a systemd of this user. Without them it is skipped: said here, never red.
box_test=tests/test_client_intake_box.py
if [ ! -f "$API/$box_test" ] || grep -q "^SKIPPED.* $box_test" "$api_out" 2>/dev/null; then
  printf '\033[33mWARNING\033[0m: the test of the closed box (%s) did NOT run here: it needs Linux with bubblewrap and a systemd of this user. So this check does not show that the box is closed. This does not fail the check.\n' "$box_test"
fi
[ -z "$not_run" ] || printf '\nNOT RUN (a setting is missing, see the start of this check):\n%s' "$not_run"
if [ -s "$failed_file" ] || [ "$mark_lost" -ne 0 ]; then
  printf '\nfailed steps:\n'
  { sed 's/^/  - /' "$failed_file"; } 2>/dev/null || echo "  - the list of failed steps could not be read"
  [ "$mark_lost" -eq 0 ] || echo "  - a failure could not be recorded"
  { rm -f "$failed_file"; } 2>/dev/null || true
  printf '\n\033[31mCHECK FAILED\033[0m\n'
  exit 1
fi
if [ -n "$not_run" ]; then
  printf '\n\033[33mCHECK NOT COMPLETE\033[0m (no step failed, but not every step ran: this is not a green check)\n'
  exit 3
fi
{ rm -rf -- "$GATE_TMP"; } 2>/dev/null || true  # green: nothing to debug; a failed run keeps .tmp/ until the next one
printf '\n\033[32mCHECK OK\033[0m (lint, typecheck, build, guards and the in-memory API tests)\n'
exit 0
