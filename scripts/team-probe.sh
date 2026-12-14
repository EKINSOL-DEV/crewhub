#!/usr/bin/env bash
# Team probe (PLAN §2, T12): one snapshot of every herdr session's agents, PUT to /api/team/snapshot.
# Runs as the agent `team-probe` (role probe) from crewhub-team-probe.timer every 30 s.
#
# Sessions: `herdr session list --json` (running ones), or the space-separated CHL_TEAM_SESSIONS.
# Every herdr call is bounded by `timeout 5`. herdr output is only ever parsed as JSON by python3 (argv/stdin, never eval'd or interpolated
# into a shell command). The key is read from its file at call time, handed to curl on stdin
# (never argv or env) and never printed.
#
# Second pass (W6a, after the snapshot PUT so the snapshot is never delayed): for a rotating slice of the
# idle/done lanes, read the visible screen (`herdr agent read`, at most 2 s each) straight into
# clients/crewhub_input.py through a pipe (no screen is ever written to disk or held in a shell variable,
# at most 64 KiB per lane, more counts as `unknown`), and PUT the lanes with `typed` or `unknown` boxes to
# /api/team/inputs: ids, a keyed hash and a length, never the text. The whole pass, reads, parsing and
# upload, shares one deadline (8 s, measured on the boot clock); a failure here is reported on stderr and
# never changes the exit status of the snapshot.
#
# Env: CREWHUB_AGENT (default team-probe), CHL_SECRETS_DIR (default ~/.config/crewhub-loops/secrets, the home from the password database),
#      CREWHUB_KEY_FILE (default $CHL_SECRETS_DIR/agent-$CREWHUB_AGENT.key),
#      CREWHUB_SOCKET (default /run/crewhub-loops/api.sock), CHL_TEAM_SESSIONS.
#      CHL_PROBE_INPUTS (default 1; 0 = no second pass; the parser is always clients/crewhub_input.py of
#      this checkout), CHL_PROBE_INPUT_BATCH (lanes per pass, default 12), CHL_PROBE_INPUT_BUDGET_S
#      (default 8), CHL_PROBE_SLOT_S (seconds per rotation slot, default 30), CHL_PROBE_SLOT (the slot
#      number itself: a test hook).
set -euo pipefail
umask 077
# CL-610.17: every python3 below runs with -I (no PYTHONPATH or other PYTHON* variable, no user site, not this folder on sys.path): the probe holds a key, and an inherited environment must not run code before it
# reads it. Each program is a standard-library script or crewhub_input.py (standard library only), so nothing needs a path.

agent=${CREWHUB_AGENT:-team-probe}
socket=${CREWHUB_SOCKET:-/run/crewhub-loops/api.sock}
key_file=${CREWHUB_KEY_FILE:-}
if [[ -z $key_file ]]; then
  key_dir=${CHL_SECRETS_DIR:-}
  if [[ -z $key_dir ]]; then
    key_dir=$(python3 -I -c 'import os, pwd, sys
try:
    print(os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".config", "crewhub-loops", "secrets"))
except KeyError:
    sys.exit(1)') || { echo "team-probe: this user has no entry in the password database, so there is no default folder: set CHL_SECRETS_DIR or CREWHUB_KEY_FILE" >&2; exit 1; }
  fi
  key_file=$key_dir/agent-$agent.key
fi
[[ $agent =~ ^[a-z0-9][a-z0-9-]{0,63}$ ]] || { echo "team-probe: bad CREWHUB_AGENT" >&2; exit 2; }

# CL-610.15, CL-651: herdr is looked up ONCE, here, with the unit's PATH, and judged before it is run by `clients/hostpath.py check-program`: the ONE rule lane-watch, postman-watch and team-probe.py use too (an
# absolute path that is its own real path, a regular executable file of root's or this user's that group and others cannot write, every folder above it through hostpath's route rule: inside a user namespace the
# overflow uid counts as root for a fixed list of system folders only). Then the ABSOLUTE path is run in every herdr call below. Hardening against mistakes (a wrong herdr in ~/.local/bin or a mise shim), not a
# boundary against a hostile agent: the same user can change this script. The first `herdr` on the PATH is the one judged; a bad one is not skipped for a later one.
hostpath_py=$(dirname -- "${BASH_SOURCE[0]}")/../clients/hostpath.py  # no environment hook: always this checkout's
herdr=$(command -v herdr || true)
if [ -z "$herdr" ]; then
  echo "team-probe: herdr is not on the PATH: not run" >&2
  exit 2
fi
if ! why=$(python3 -I "$hostpath_py" check-program "$herdr" 2>&1); then
  echo "team-probe: herdr is not run: ${why:-$herdr cannot be run}" >&2
  exit 2
fi
export TEAM_PROBE_HERDR=$herdr  # for the one python reader below

work=$(mktemp -d "${TMPDIR:-/tmp}/team-probe.XXXXXX")
trap 'rm -rf "$work"' EXIT

sessions=()
if [ -n "${CHL_TEAM_SESSIONS:-}" ]; then
  read -r -a sessions <<<"$CHL_TEAM_SESSIONS"
else
  # CL-295: at most 1 MiB of any herdr answer reaches the disk (`head -c`; a herdr that writes more gets SIGPIPE and the pipeline fails; a truncated answer does not parse and is skipped)
  if timeout -k 1 5 "$herdr" session list --json 2>/dev/null | head -c 1048576 >"$work/sessions.json"; then
    mapfile -t sessions < <(python3 -I -c '
import json, sys
try:
    doc = json.load(open(sys.argv[1], encoding="utf-8"))
    for s in doc["sessions"]:
        if s.get("running") and isinstance(s.get("name"), str):
            print(s["name"])
except (OSError, ValueError, KeyError, TypeError):
    pass' "$work/sessions.json")
  fi
  [ ${#sessions[@]} -gt 0 ] || sessions=(default)
fi
sessions=("${sessions[@]:0:64}")  # CL-295: the server takes 64 sessions at most (domain/team.py): the rest is not even queried

args=()
i=0
for s in "${sessions[@]}"; do
  [[ $s =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || { echo "team-probe: skipping session with an odd name" >&2; continue; }
  if timeout -k 1 5 "$herdr" --session "$s" agent list 2>/dev/null | head -c 1048576 >"$work/agents-$i.json"; then
    args+=("$s" "$work/agents-$i.json")
  else
    echo "team-probe: herdr agent list failed for session $s" >&2
  fi
  i=$((i + 1))
done
[ ${#args[@]} -gt 0 ] || { echo "team-probe: no herdr session answered" >&2; exit 1; }

python3 -I - "$work/snapshot.json" "${args[@]}" <<'PY'
import json, re, sys
from datetime import datetime, timezone

STATUSES = {"working", "idle", "done", "blocked", "unknown"}
SECRET = re.compile(
    r"(ch[lphs]_[A-Za-z0-9_-]{8,}|lin_api_\S+|gh[po]_\S+|github[_]pat_\S+|glpat-\S+|sk-[A-Za-z0-9_-]{16,}"
    r"|xox[abprs]-\S+|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]*)*|Bearer\s+\S+"
    r"|(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*\S+)",
    re.IGNORECASE,
)
# whole ANSI sequences first (CSI, OSC, two-byte escapes), then any control character left over
ANSI = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[@-Z\\-_]"
)
CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}")

def clean(text, limit):
    text = SECRET.sub("[redacted]", CTRL.sub(" ", ANSI.sub("", str(text)))).strip()
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"

def ident(value):
    return value if isinstance(value, str) and IDENT.fullmatch(value) else None

out, pairs = sys.argv[1], sys.argv[2:]
sessions, done = [], set()
for name, path in zip(pairs[::2], pairs[1::2]):
    if name in done:
        continue
    done.add(name)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        raw = doc["result"]["agents"]
        if not isinstance(raw, list):
            continue
    except (OSError, ValueError, KeyError, TypeError):
        continue
    agents, seen = [], set()
    for a in raw:
        if not isinstance(a, dict):
            continue
        pane = ident(a.get("pane_id"))
        nm = ident(a.get("name")) or pane
        if nm is None or nm in seen:
            continue
        seen.add(nm)
        status = a.get("agent_status")
        tokens = a.get("tokens")
        candidates = [tokens.get("context") if isinstance(tokens, dict) else None,
                      a.get("terminal_title_stripped"), a.get("terminal_title")]
        ctx = next((c for c in candidates if isinstance(c, str) and clean(c, 200)), None)
        agents.append({
            "name": nm,
            "status": status if status in STATUSES else "unknown",
            "paneId": pane,
            "workspaceId": ident(a.get("workspace_id")),
            "contextLine": clean(ctx, 200) if ctx is not None else None,
        })
    sessions.append({"name": name, "agents": agents})
if not sessions:
    print("team-probe: no session output could be parsed", file=sys.stderr)
    sys.exit(1)
ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
with open(out, "w", encoding="utf-8") as f:
    json.dump({"v": 1, "ts": ts, "sessions": sessions}, f, ensure_ascii=False)
PY

[ -r "$key_file" ] || { echo "team-probe: cannot read the key file $key_file" >&2; exit 1; }
key=$(<"$key_file")
[[ $key =~ ^chl_[A-Za-z0-9_-]+$ ]] || { echo "team-probe: the key file does not hold a chl_ key" >&2; exit 1; }

# CL-205: a deploy recreates the API and the socket is gone for a few seconds. Wait for it, once, before the first request: the socket is there AND takes a
# connection (a bare connect, no request: it is the connect that is waited for, never an answer of the API). Bounded (CHL_PROBE_SOCKET_WAIT_S, 0..15, default
# 10: the unit allows 20 s), one stderr line when a wait was needed; on a timeout the requests below fail as before.
wait_s=${CHL_PROBE_SOCKET_WAIT_S:-10}
[[ $wait_s =~ ^[0-9]+$ && $wait_s -le 15 ]] || wait_s=10
socket_ready() {
  [ -S "$socket" ] && python3 -I -c 'import socket,sys
s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM); s.settimeout(2); s.connect(sys.argv[1])' "$socket" 2>/dev/null
}
waited=0
until socket_ready; do
  [ "$waited" -ge "$wait_s" ] && break
  [ "$waited" -eq 0 ] && echo "team-probe: the API socket is not ready; waiting up to ${wait_s} s" >&2
  sleep 1
  waited=$((waited + 1))
done

# PUT a JSON file to the API and print the HTTP status ($3: curl --max-time, default 10). `printf` is a
# builtin: the key never shows up in a process list. curl reads its config from stdin.
put_json() {
  printf 'header = "Authorization: Bearer %s"\n' "$key" | curl --silent --show-error --max-time "${3:-10}" \
    --unix-socket "$socket" --config - \
    --request PUT --header 'Content-Type: application/json' --header 'Host: localhost' \
    --data-binary "@$2" --output "$work/response.txt" --write-out '%{http_code}' \
    "http://localhost$1"
}

code=$(put_json /api/team/snapshot "$work/snapshot.json") || { echo "team-probe: request failed" >&2; exit 1; }
if [ "$code" != 204 ]; then
  echo "team-probe: PUT /api/team/snapshot answered $code" >&2
  head -c 300 "$work/response.txt" >&2 || true
  unset key
  exit 1
fi

# -- second pass: unsent input (W6a) ----------------------------------------------------------------
# Centiseconds on a clock that does not jump: /proc/uptime (falls back to the wall clock).
now_cs() {
  local up
  if read -r up _ </proc/uptime 2>/dev/null; then echo $(( 10#${up%.*} * 100 + 10#${up#*.} )); else
    echo $(( ${EPOCHREALTIME/./} / 10000 )); fi
}
# Seconds left until $deadline_cs, capped at $1 (a timeout for the next step), e.g. `1.85`; fails when
# less than 0.1 s is left. The grace for `timeout -k` is taken off, so TERM at the returned time and KILL
# after the grace both fall inside the deadline.
KILL_GRACE=0.2
left_s() {
  local cap_cs=$(( $1 * 100 )) left=$(( deadline_cs - $(now_cs) - 20 ))
  [ "$left" -ge 10 ] || return 1
  [ "$left" -le "$cap_cs" ] || left=$cap_cs
  printf '%d.%02d' $(( left / 100 )) $(( left % 100 ))
}

# `timeout` puts the command in a process group of its own and signals the whole group: TERM at the time
# limit, and KILL after $KILL_GRACE for whatever ignores TERM.
run_bounded() {
  local t=$1
  shift
  timeout -k "$KILL_GRACE" "$t" "$@"
}

input_pass() {
  local parser
  parser=$(dirname "${BASH_SOURCE[0]}")/../clients/crewhub_input.py  # CL-610.14: the one parser, no environment hook
  [ -r "$parser" ] || { echo "team-probe: input pass skipped, no parser at $parser" >&2; return 0; }
  local batch=${CHL_PROBE_INPUT_BATCH:-12} budget=${CHL_PROBE_INPUT_BUDGET_S:-8}
  [[ $batch =~ ^[0-9]+$ && $batch -ge 1 && $budget =~ ^[0-9]+$ && $budget -ge 1 ]] \
    || { echo "team-probe: bad input pass settings" >&2; return 1; }
  deadline_cs=$(( $(now_cs) + budget * 100 ))
  local t

  # Idle/done lanes of the snapshot, sorted; the slice for this pass rotates with the clock
  # (stateless): lane i is read when i mod k == slot mod k, k = ceil(lanes / batch).
  t=$(left_s 5) || { echo "team-probe: input pass out of time" >&2; return 1; }
  run_bounded "$t" python3 -I - "$work/snapshot.json" "$batch" \
    "${CHL_PROBE_SLOT:-$(( $(date +%s) / ${CHL_PROBE_SLOT_S:-30} ))}" >"$work/lanes.tsv" <<'PY' || return 1
import json, math, re, sys
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}")
snap, batch, slot = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
lanes = []
for s in json.load(open(snap, encoding="utf-8"))["sessions"]:
    for a in s["agents"]:
        if a["status"] in ("idle", "done") and a.get("paneId") and IDENT.fullmatch(a["name"]):
            lanes.append((s["name"], a["name"], a["paneId"], a["status"]))
lanes.sort()
k = max(1, math.ceil(len(lanes) / batch))
for i, lane in enumerate(lanes):
    if i % k == slot % k:
        print("\t".join(lane))
PY

  # One pipe per lane: herdr -> parser. Nothing lands on disk. A pipeline that fails (herdr error or
  # timeout, parser error) contributes nothing: half a screen is no evidence. Whatever the parser prints
  # is one JSON line of ids, a hash and a length.
  local session name pane status line read=0
  : >"$work/report.jsonl"
  while IFS=$'\t' read -r session name pane status; do
    if ! t=$(left_s 2); then
      echo "team-probe: input pass out of time after $read lanes" >&2
      break
    fi
    read=$((read + 1))
    if line=$(run_bounded "$t" "$herdr" --session "$session" agent read "$name" --source visible --format ansi --lines 12 2>/dev/null \
        | run_bounded "$t" python3 -I "$parser" --lane --session "$session" --name "$name" --pane "$pane" --status "$status"); then
      [ -z "$line" ] || printf '%s\n' "$line" >>"$work/report.jsonl"
    fi
  done <"$work/lanes.tsv"

  [ -s "$work/report.jsonl" ] || return 0  # nothing typed anywhere: nothing to send
  t=$(left_s 5) || { echo "team-probe: input pass out of time before the upload" >&2; return 1; }
  run_bounded "$t" python3 -I "$parser" --report <"$work/report.jsonl" >"$work/inputs.json" || return 1
  t=$(left_s 10) || { echo "team-probe: input pass out of time before the upload" >&2; return 1; }
  local answer
  answer=$(put_json /api/team/inputs "$work/inputs.json" "$t") || { echo "team-probe: inputs request failed" >&2; return 1; }
  if [ "$answer" != 204 ]; then
    echo "team-probe: PUT /api/team/inputs answered $answer" >&2
    head -c 300 "$work/response.txt" >&2 || true
    return 1
  fi
}
if [ "${CHL_PROBE_INPUTS:-1}" != 0 ]; then
  input_pass || echo "team-probe: the input pass failed (the snapshot was sent)" >&2
fi

# -- third pass: runtime (AG3 spike) --------------------------------------------------------------
# A rotating slice of panes, read-only process-info. No process environment or credential files are
# opened. Raw process-info stays in a pipe, capped at 64 KiB; only allowlisted values reach disk/API.
# CHL_PROBE_RUNTIME=0 disables this pass; CHL_PROBE_RUNTIME_BATCH (12), BUDGET_S (3) bound it.
runtime_pass() {
  local budget=${CHL_PROBE_RUNTIME_BUDGET_S:-3} batch=${CHL_PROBE_RUNTIME_BATCH:-12} t answer
  [[ $budget =~ ^[0-9]+$ && $budget -ge 1 && $budget -le 3 && $batch =~ ^[0-9]+$ && $batch -ge 1 && $batch -le 200 ]] \
    || { echo "team-probe: bad runtime pass settings" >&2; return 1; }
  deadline_cs=$(( $(now_cs) + budget * 100 ))
  t=$(left_s 1) || return 1
  # Existing read API, authenticated as the probe. Only names and session ids are kept; the raw
  # response stays in a capped pipe. If this lookup fails, skip observations rather than guess.
  printf 'header = "Authorization: Bearer %s"\n' "$key" | curl --silent --show-error --fail \
    --max-time "$t" --max-filesize 65536 --unix-socket "$socket" --config - \
    --header 'Host: localhost' http://localhost/api/agents | \
    run_bounded "$t" python3 -I -c '
import json,re,sys
raw=sys.stdin.buffer.read(65537)
if len(raw)>65536: sys.exit(1)
doc=json.loads(raw)
names,sessions=set(),set()
for agent in doc["agents"]:
    name=agent.get("id")
    if isinstance(name,str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,31}",name): names.add(name)
    for session in (agent.get("herdrSession"),(agent.get("lane") or {}).get("session")):
        if isinstance(session,str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}",session): sessions.add(session)
json.dump({"names":sorted(names),"sessions":sorted(sessions)},sys.stdout)
' >"$work/known-runtime.json" 2>/dev/null || return 1
  t=$(left_s 3) || return 1
  run_bounded "$t" python3 -I - "$work/snapshot.json" "$work/runtime.json" "$batch" \
    "${CHL_PROBE_SLOT:-$(( $(date +%s) / ${CHL_PROBE_SLOT_S:-30} ))}" "$work/known-runtime.json" "${args[@]}" <<'PY' || return 1
import json, math, os, re, subprocess, sys, time
from uuid import UUID

SESSION = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
PANE = re.compile(r"^w[0-9A-Za-z]{1,6}:p[0-9A-Za-z]{1,8}$")  # a herdr pane id (CL-211): letters AND digits in both parts, as ids.PANE_ID_PATTERN
MODEL = re.compile(r"^(claude|gpt|o[0-9]|gemini)-[a-z0-9.-]{1,48}(\[1m\])?$")  # a model id as `--model` says it, with the one known bracket form [1m] (CL-212): as ids.OBSERVED_MODEL_PATTERN
EFFORT = {"minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
MODES = {"default", "bypassPermissions", "acceptEdits", "plan", "dontAsk"}

def shaped(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None

def conversation(value):
    if not isinstance(value, str):
        return None
    try:
        return value if str(UUID(value)) == value else None
    except ValueError:
        return None

def read_process(session, pane):
    # timeout owns the subprocess group and kills it even if the reader ignores TERM. A flood is
    # discarded whole and killed immediately. Neither stderr nor cmdline is logged or persisted.
    proc = subprocess.Popen(
        ["timeout", "-k", "0.1", "0.6", os.environ["TEAM_PROBE_HERDR"], "--session", session,
         "pane", "process-info", "--pane", pane],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    try:
        raw = proc.stdout.read(65537)
        if len(raw) > 65536:
            proc.terminate()
            return None
        if proc.wait(timeout=0.8) != 0:
            return None
        info = json.loads(raw)["result"]["process_info"]
        if info.get("pane_id") != pane:
            return None
        candidates = []
        for process in info["foreground_processes"]:
            argv = process.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
                continue
            kind = os.path.basename(argv[0])
            if kind in ("claude", "codex", "opencode"):
                candidates.append((kind, argv[1:]))
        return candidates[0] if len(candidates) == 1 else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired):
        return None
    finally:
        if proc.poll() is None:
            # Let timeout's KILL grace expire; do not orphan a TERM-ignoring herdr.
            try:
                proc.wait(timeout=0.8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()

def observed(kind, argv):
    values = {"model": [], "effort": [], "permissionMode": []}
    i = 0
    while i < len(argv):
        flag = argv[i]
        if flag == "--":
            break
        i += 1
        if flag == "--dangerously-skip-permissions" and kind == "claude":
            values["permissionMode"].append("bypassPermissions")
            continue
        key, sep, value = flag.partition("=")
        field = {"--model": "model", "-m": "model"}.get(key)
        if kind == "claude":
            field = {"--effort": "effort", "--permission-mode": "permissionMode"}.get(key, field)
        if kind == "codex" and key in ("-c", "--config"):
            if not sep and i < len(argv):
                value = argv[i]
                i += 1
            if value.startswith("model_reasoning_effort="):
                values["effort"].append(value.split("=", 1)[1].strip('"\''))
            continue
        if not field:
            ignored = {
                "claude": {"--resume", "-r", "--permission-mode"},
                "codex": {"-a", "--ask-for-approval", "-s", "--sandbox", "-C", "--cd", "--resume"},
                "opencode": {"--session", "-s"},
            }[kind]
            if key in ignored:
                if not sep:
                    i += 1
                continue
            if kind == "codex" and flag == "resume" and i < len(argv):
                i += 1
                continue
            break
        if field:
            if not sep and i < len(argv):
                value = argv[i]
                i += 1
            values[field].append(value)
    out = {"kind": kind, "model": None, "effort": None, "account": None, "permissionMode": None}
    for field, found in values.items():
        if len(found) != 1:
            continue  # duplicate/absent flags are unknown, never guesses from defaults
        value = found[0]
        if field == "model" and MODEL.fullmatch(value):
            out[field] = value
        elif field == "effort" and value in EFFORT:
            out[field] = value
        elif field == "permissionMode" and value in MODES:
            out[field] = value
    return out

snap, out_path, batch, slot, known_path = sys.argv[1:6]
known = json.load(open(known_path, encoding="utf-8"))
registered = set(known["names"])
known_sessions = set(known["sessions"])
metadata = {}
for session, path in zip(sys.argv[6::2], sys.argv[7::2]):
    try:
        for agent in json.load(open(path, encoding="utf-8"))["result"]["agents"]:
            key = (session, agent.get("name"), agent.get("pane_id"))
            resume = agent.get("agent_session") or {}
            metadata.setdefault(key, conversation(resume.get("value")))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
lanes = []
for session in json.load(open(snap, encoding="utf-8"))["sessions"]:
    if not shaped(session["name"], SESSION) or session["name"] not in known_sessions:
        continue
    for agent in session["agents"]:
        if shaped(agent["name"], NAME) and agent["name"] in registered:
            lanes.append((session["name"], agent["name"], shaped(agent.get("paneId"), PANE)))
lanes.sort(key=lambda lane: lane[:2])
k = max(1, math.ceil(len(lanes) / int(batch)))
rows = []
# Stop reading early to reserve time for the upload. Unread lanes in the slice report unknown.
until = time.monotonic() + 1.2
for i, (session, name, pane) in enumerate(lanes):
    if i % k != int(slot) % k:
        continue
    result = read_process(session, pane) if pane is not None and time.monotonic() < until else None
    fields = observed(*result) if result else dict.fromkeys(("kind", "model", "effort", "account", "permissionMode"))
    rows.append({"session": session, "name": name, "pane": pane,
                 "sessionId": metadata.get((session, name, pane)), **fields})
with open(out_path, "w", encoding="utf-8") as f:
    json.dump({"v": 1, "lanes": rows}, f)
PY
  t=$(left_s 3) || { echo "team-probe: runtime pass out of time before upload" >&2; return 1; }
  answer=$(put_json /api/team/runtime "$work/runtime.json" "$t") || return 1
  if [ "$answer" != 204 ]; then
    # Feature off (409) is expected until Agents Management is enabled. Never print body contents.
    [ "$answer" = 409 ] || echo "team-probe: PUT /api/team/runtime answered $answer" >&2
  fi
}
if [ "${CHL_PROBE_RUNTIME:-1}" != 0 ]; then
  runtime_pass || echo "team-probe: runtime pass failed (the snapshot was sent)" >&2
fi
unset key
