#!/usr/bin/env python3
"""fake_herdr: a stand-in for `herdr` in tests (`--session S agent list|prompt NAME TEXT|read NAME ...|send-keys NAME KEY`,
`--session S pane get|close PANE`, `--session S server`, `session list [--json]|stop NAME|delete NAME`).

Put a `herdr` wrapper for this file on PATH. State lives in `$FAKE_HERDR_DIR`:

    config.json  {"sessions": {"acme": {"press-lead": "idle", "postman": "idle"}},
                  "list": "ok"|"fail"|"hang"|"garbage",
                  "prompt": {"default": "ok", "press-lead": "fail"},
                  "screens": {"press-lead": "<ansi text `agent read` prints>"}, "default_screen": "<for the others>",
                  "panes": {"press-lead": "w1:p2"},
                  "seqs": {"press-lead": 12}, "revisions": {"press-lead": 3}, "contexts": {"press-lead": "status line"},
                  "enter": {"press-lead": "submit"|"ignore"},
                  "exit": {"default": "leave"|"stay"|"pane"|"swap:<name>", "dev-2": ...},
                  "shells": ["w1:p7"], "pane_pids": {"w1:p2": 4242}, "pane_close": "ok"|"fail"|"hang"}

`shell_helper_ms` (N): after every `pane run` the SHELL shows a second foreground process (the prompt's helpers) for N milliseconds. `hide_session_until_turn` (CL-183): a started agent's `agent_session` is not listed until a prompt was delivered to it (`session_never_listed`: not even then). `listing_lag` (N): after a `leave` the exited agent is still LISTED by the next N `agent list` calls while its process is gone (what real herdr does). A delivered `agent prompt NAME /exit` ends the agent as `exit[NAME]` says: `leave` (the default: it leaves the
agent list, its pane stays as a shell in `shells`), `stay` (it ignores the line), `pane` (the pane goes too) or
`swap:<name>` (the pane is taken over by an agent `<name>`).
`pane get PANE` answers for the pane of a listed agent or a shell, else `pane_not_found` (exit 1) like herdr.
`pane close PANE` removes the pane and its agent; `fail` answers an error and keeps it.

`agent read NAME ...` prints `screens[NAME]`, else `default_screen`, else an empty input box (exit 1 when
`default_screen` is null). `agent send-keys NAME enter` is
logged; `echo[NAME]` says what a later `agent prompt NAME TEXT` leaves in the box: `typed` (the screen becomes
`templates["typed"]` with `{TEXT}` replaced: the unsent-line bug) or `submitted` (an empty box, lane `working`).
With `enter[NAME] == "submit"` the lane's screen becomes `screens["<empty>"]` and its status `working`.
    calls.jsonl  one line per call: {"argv": [...], "delivered": bool, "t": epoch seconds}; with
                 `prompt_delay` (seconds) a prompt also logs {"argv": ["prompt-end", NAME], "t": ...}

Prompt modes: `ok` (exit 0, delivered), `fail` (exit 1, not delivered), `hang` (sleeps, not
delivered), `deliver_hang` (delivered, then sleeps: an ambiguous send), `deliver_fail` (delivered,
exit 1). The list output has the shape of the real `herdr agent list`.

Shapes follow the real herdr (0.9.0) (no contract test pins them now): a success is JSON
(or the screen) on stdout; an error is `{"error": {"code", "message"}, "id": "cli:<group>:<call>"}` on STDERR with
exit 1 (`server_not_running` for a session that is not in `sessions`, `agent_not_found`, `pane_not_found`); wrong
arguments exit 2 with a line on stderr. A screen read ends its lines with CRLF and has no newline at the end.
"""

import json
import re
import os
import sys
import time
from pathlib import Path

HANG_SECONDS = 120
# What a lane with nothing typed shows, unless `default_screen` says otherwise (an explicit null: the read fails).
def shell_screen(config: dict) -> str:
    """What a pane of an idle shell shows: `config["shell_screen"]` (CL-183: a starship prompt `~/dir ❯` with and without the trailing non-breaking space, in ANSI colour), else `disposable$ `."""
    return str(config.get("shell_screen", "disposable$ "))


EMPTY_BOX = "\u2500" * 40 + "\r\n\u276f\u00a0\r\n" + "\u2500" * 40
READ_SOURCES = ("visible", "recent", "recent-unwrapped", "detection")
READ_FORMATS = ("text", "ansi")


def pane_of(config: dict, name: str) -> str:
    return config.get("panes", {}).get(name, f"w1:p-{name}")


def pane_owner(config: dict, session: str | None, pane: str) -> str | None:
    for name in config.get("sessions", {}).get(session) or {}:
        if pane_of(config, name) == pane:
            return name
    return None


def known_pane(config: dict, owner: str | None, pane: str) -> bool:
    """A pane herdr still has: one with an agent, a shell left behind, or one with a screen of its own."""
    return bool(owner) or pane in config.get("shells", []) or pane in config.get("pane_screens", {})


def all_panes(config: dict, session: str | None) -> list[str]:
    """Every pane herdr has: those of the session's agents, shells left behind, panes with a screen of their own."""
    found: list[str] = [pane_of(config, name) for name in config.get("sessions", {}).get(session) or {}]
    for pane in [*config.get("shells", []), *config.get("pane_screens", {})]:
        if pane not in found:
            found.append(pane)
    return found


def pane_entry(pane: str, config: dict | None = None) -> dict:
    """The fields of a `pane list` entry (names and types as the real herdr prints them; the contract test pins them)."""
    workspace = pane.split(":")[0]
    made = {c["pane"]: c["cwd"] for c in (config or {}).get("created", [])}
    return {
        "pane_id": pane, "workspace_id": workspace, "tab_id": f"{workspace}:t1", "terminal_id": f"term_{pane}",
        "cwd": made.get(pane, "/"), "focused": False, "label": "", "revision": 1,
    }


def make_pane(args: list[str], config: dict, session: str | None, root: Path, log) -> int:
    """`pane split --pane P --direction right|down --cwd C` and `tab create --workspace W --cwd C`: a new pane at a
    shell prompt, in the anchor's workspace. `split`/`tab` in the config: `ok` (default), `fail` (nothing made, exit 1),
    `deliver_fail` (the pane IS made, exit 1: a lost answer), `no_result` (made, no pane id in the answer) or `hang`. The answer
    shapes are herdr's (the lead, seen live): `pane split` -> `result.pane.pane_id`; `tab create` -> `result.tab` and
    `result.root_pane.pane_id`. A mutating call is never run against a real herdr by any test. NOTHING real is created, ever."""
    log()
    call = " ".join(args[:2])
    options = {}
    envs: list[str] = []  # every `--env KEY=VALUE` (the real herdr takes several); `--no-focus` / `--focus` are flags
    no_focus = False
    rest = args[2:]
    while rest:
        if rest[0] == "--env" and len(rest) >= 2:
            envs.append(rest[1])
            rest = rest[2:]
        elif rest[0] in ("--no-focus", "--focus"):
            no_focus = rest[0] == "--no-focus"
            rest = rest[1:]
        elif rest[0] in ("--pane", "--workspace", "--direction", "--cwd", "--label") and len(rest) >= 2:
            options.setdefault(rest[0], rest[1])
            rest = rest[2:]
        else:
            print(f"unknown option: {rest[0]}", file=sys.stderr)
            return 2
    if args[0] == "pane":
        if "--pane" not in options or options.get("--direction") not in ("right", "down") or "--cwd" not in options:
            print("missing option", file=sys.stderr)
            return 2
    elif "--workspace" not in options or "--cwd" not in options:
        print("missing option", file=sys.stderr)
        return 2
    if session not in config.get("sessions", {}):
        return not_running(call.replace(" ", ":"), session)
    mode = config.get("split" if args[0] == "pane" else "tab", "ok")
    if mode == "hang":
        time.sleep(HANG_SECONDS)
    if args[0] == "pane":
        anchor = options["--pane"]
        if anchor not in all_panes(config, session):
            return not_found("split", anchor)
        workspace = anchor.split(":")[0]
    else:
        workspace = options["--workspace"]
        if workspace not in {p.split(":")[0] for p in all_panes(config, session)}:
            return refuse("tab:create", "workspace_not_found", f"workspace {workspace} not found")
    if mode == "fail":
        return refuse(call.replace(" ", ":"), "internal", "cannot create the pane")
    number = int(config.get("next_pane", 100))
    config["next_pane"] = number + 1
    pane = f"{workspace}:p{number}"
    config.setdefault("shells", []).append(pane)
    config.setdefault("pane_screens", {})[pane] = shell_screen(config)
    config.setdefault("created", []).append({"call": call, "pane": pane, "cwd": options["--cwd"], "env": envs, "no_focus": no_focus})
    (root / "config.json").write_text(json.dumps(config))
    if mode == "deliver_fail":
        return refuse(call.replace(" ", ":"), "internal", "the answer was lost")
    if mode == "no_result":  # made, and the answer carries no pane id
        print(json.dumps({"id": f"cli:{call.replace(' ', ':')}", "result": {"type": "ok"}}))
        return 0
    node = {"pane_id": pane, "workspace_id": workspace}
    body = (
        {"pane": node}
        if args[0] == "pane"
        else {"tab": {"tab_id": f"{workspace}:t2", "workspace_id": workspace}, "root_pane": node}
    )
    print(json.dumps({"id": f"cli:{call.replace(' ', ':')}", "result": body}))
    return 0


def make_workspace(args: list[str], config: dict, session: str | None, root: Path, log) -> int:
    """`workspace create --cwd C`: a NEW workspace with one tab and one root pane at a shell prompt (CL-43 O6c, the first lane of an
    install). `workspace` in the config: `ok` (default), `fail` (nothing made, exit 1), `deliver_fail` (made, exit 1: a lost answer),
    `no_result` (made, no ids in the answer), `odd` (made, an answer of another shape: the pane of ANOTHER workspace), `hang`. The answer
    shape is herdr's (the lead, seen live): `result.workspace.workspace_id`, `result.tab.tab_id`, `result.root_pane.pane_id`.
    A mutating call is never run against a real herdr by any test. NOTHING real is created, ever."""
    log()
    cwd = None
    label = None
    envs: list[str] = []  # `workspace create --cwd C [--label T] [--env K=V]... [--focus|--no-focus]`; the old exact form `--cwd C` still works
    no_focus = False
    rest = args[2:]
    while rest:
        if rest[0] == "--env" and len(rest) >= 2:
            envs.append(rest[1])
            rest = rest[2:]
        elif rest[0] in ("--no-focus", "--focus"):
            no_focus = rest[0] == "--no-focus"
            rest = rest[1:]
        elif rest[0] in ("--cwd", "--label") and len(rest) >= 2:
            if rest[0] == "--cwd":
                cwd = rest[1]
            else:
                label = rest[1]
            rest = rest[2:]
        else:
            print("missing option", file=sys.stderr)
            return 2
    if cwd is None:
        print("missing option", file=sys.stderr)
        return 2
    if session not in config.get("sessions", {}):
        return not_running("workspace:create", session)
    mode = config.get("workspace", "ok")
    if mode == "hang":
        time.sleep(HANG_SECONDS)
    if mode == "fail":
        return refuse("workspace:create", "internal", "cannot create the workspace")
    number = int(config.get("next_workspace", 50))
    config["next_workspace"] = number + 1
    workspace, pane = f"w{number}", f"w{number}:p1"
    config.setdefault("shells", []).append(pane)
    config.setdefault("pane_screens", {})[pane] = shell_screen(config)
    config.setdefault("created", []).append({"call": "workspace create", "pane": pane, "cwd": cwd, "label": label, "env": envs, "no_focus": no_focus})
    (root / "config.json").write_text(json.dumps(config))
    if mode == "deliver_fail":
        return refuse("workspace:create", "internal", "the answer was lost")
    if mode == "no_result":
        print(json.dumps({"id": "cli:workspace:create", "result": {"type": "ok"}}))
        return 0
    node = {"pane_id": "w1:p9" if mode == "odd" else pane, "workspace_id": workspace}
    body = {"workspace": {"workspace_id": workspace}, "tab": {"tab_id": f"{workspace}:t1", "workspace_id": workspace}, "root_pane": node}
    print(json.dumps({"id": "cli:workspace:create", "result": body}))
    return 0


def refuse(call: str, code: str, message: str) -> int:
    """An error the way herdr says it: JSON on stderr, exit 1."""
    print(json.dumps({"error": {"code": code, "message": message}, "id": f"cli:{call}"}), file=sys.stderr)
    return 1


def not_found(call: str, pane: str) -> int:
    return refuse(f"pane:{call}", "pane_not_found", f"pane {pane} not found")


def not_running(call: str, session: str | None) -> int:
    where = f"sessions/{session}/herdr.sock"
    hint = f"run `herdr session attach {session}` to start or attach it"
    return refuse(call, "server_not_running", f"no herdr server is running at {where}; {hint}")


def read_options(options: list[str]) -> tuple[int, str] | None:
    """What herdr says about the options of a screen read: `None` when it takes them, else (exit, stderr line)."""
    rest = iter(options)
    for option in rest:
        if option == "--ansi":
            continue
        if option not in ("--source", "--lines", "--format"):
            return 2, f"unknown option: {option}"
        value = next(rest, None)
        if value is None:
            return 2, f"missing value for {option}"
        if option == "--source" and value not in READ_SOURCES:
            return 1, f'Error: Custom {{ kind: Other, error: "invalid read source: {value}" }}'
        if option == "--format" and value not in READ_FORMATS:
            return 1, f'Error: Custom {{ kind: Other, error: "invalid read format: {value}" }}'
        if option == "--lines" and not (value.isascii() and value.isdecimal()):
            return 1, f'Error: Custom {{ kind: Other, error: "invalid value for --lines: {value}" }}'
    return None


def main(argv: list[str]) -> int:
    root = Path(os.environ["FAKE_HERDR_DIR"])
    config = json.loads((root / "config.json").read_text())
    args = list(argv)
    session = None
    if args[:1] == ["--session"] and len(args) >= 2:
        session, args = args[1], args[2:]
    delivered = False

    def log() -> None:
        with open(root / "calls.jsonl", "a", encoding="utf-8") as handle:
            handle.write(
                json.dumps({"argv": argv, "delivered": delivered, "t": time.time()}) + "\n"
            )

    if args[:2] == ["agent", "list"] and session in config.get("hang_agent_list", []):
        time.sleep(float(config.get("hang_seconds", 30)))  # a server that accepts the call and never answers (a test of the caller's timeout)
    if args == ["server"]:
        # `herdr --session S server` (the deploy lead's live probe, herdr 0.9.0): it STARTS the session's headless server, prints the api socket, the client
        # socket and the log path, and blocks. The fake registers the session as running and returns at once (a test cannot block on it).
        if session is None:
            print("fake_herdr: the default server is not started by the fake", file=sys.stderr)
            return 2
        log()
        config.setdefault("sessions", {}).setdefault(session, {})
        config.setdefault("stopped", [])
        if session in config["stopped"]:
            config["stopped"].remove(session)
        (root / "config.json").write_text(json.dumps(config))
        print(f"api socket: /run/fake-herdr/sessions/{session}/herdr.sock")
        print(f"client socket: /run/fake-herdr/sessions/{session}/herdr-client.sock")
        print(f"log: /run/fake-herdr/sessions/{session}/herdr-server.log")
        return 0
    if args[:2] == ["session", "list"]:
        # `session list --json` = {"sessions": [{"default", "name", "running", "session_dir", "socket_path"}]}: a session whose server runs, and a stopped
        # one whose directory is still there (until `session delete`)
        if [a for a in args[2:] if a != "--json"]:
            print("unknown option", file=sys.stderr)
            return 2
        log()
        running = list(config.get("sessions", {}))
        stopped = [s for s in config.get("stopped", []) if s not in running]
        rows = [
            {"default": False, "name": name, "running": name in running, "session_dir": f"/run/fake-herdr/sessions/{name}", "socket_path": f"/run/fake-herdr/sessions/{name}/herdr.sock"}
            for name in [*running, *stopped]
        ]
        if "--json" in args[2:]:
            print(json.dumps({"sessions": rows}))
        else:
            print("name  running  socket_path")
            for row in rows:
                print(f"{row['name']}  {'yes' if row['running'] else 'no'}  {row['socket_path']}")
        return 0
    if args[:2] == ["session", "stop"] or args[:2] == ["session", "delete"]:
        if len(args) != 3 or session is not None:
            print("usage: session stop|delete NAME", file=sys.stderr)
            return 2
        log()
        name = args[2]
        sessions, stopped = config.setdefault("sessions", {}), config.setdefault("stopped", [])
        if args[1] == "stop":
            if name not in sessions:
                return refuse("session:stop", "session_not_running", f"session {name} is not running")
            del sessions[name]
            stopped.append(name)
            print(f"stopped session {name}")
        else:
            if name in sessions:
                return refuse("session:delete", "session_running", f"session {name} is running; stop it first")
            if name in stopped:
                stopped.remove(name)
            print(f"deleted session {name}")
        (root / "config.json").write_text(json.dumps(config))
        return 0
    if args[:2] == ["status", "server"]:
        # `status server [--json]`: exit 0 whether the server runs or not. The unnamed DEFAULT server (the session
        # "default", or no --session) reports `session: null` in the JSON; a named one reports its name (the live
        # contract run of CL-84 found the difference).
        extra = [option for index, option in enumerate(args[2:]) if option != "--json" or index > 0]
        if extra:
            print(f"unknown option: {extra[0]}", file=sys.stderr)
            return 2
        log()
        name = session or "default"
        running = name in config.get("sessions", {})
        if "--json" in args[2:]:
            socket = f"/run/fake-herdr/{'herdr.sock' if name == 'default' else f'sessions/{name}/herdr.sock'}"
            print(
                json.dumps(
                    {
                        "status": "running" if running else "not_running",
                        "running": running,
                        "socket": socket,
                        "session": None if name == "default" else name,
                    }
                )
            )
        else:
            print("status: running" if running else "status: not running")
        return 0
    if args[:2] == ["agent", "list"] and len(args) == 2:
        log()
        mode = config.get("list", "ok")
        agents = config.get("sessions", {}).get(session)
        if mode == "hang":
            time.sleep(HANG_SECONDS)
        if mode == "garbage":  # exit 0 and something that is not JSON (a test of how callers treat a broken herdr)
            print("<<not json \x00 {[ garbage>>")
            return 0
        if agents is None:
            return not_running("agent:list", session)
        if mode == "fail":
            print("herdr: session not reachable", file=sys.stderr)
            return 1
        listing = [
            {
                "name": n,
                "agent_status": status,
                "agent": config.get("agent_types", {}).get(n, "claude"),
                "pane_id": pane_of(config, n),
                **(
                    {"agent_session": {"value": config["session_ids"][n]}}
                    if n in config.get("session_ids", {})
                    else {}
                ),
                # optional, default unchanged: what the real `agent list` shows per agent (herdr 0.9.0)
                **({"state_change_seq": config["seqs"][n]} if n in config.get("seqs", {}) else {}),
                **({"revision": config["revisions"][n]} if n in config.get("revisions", {}) else {}),
                **({"tokens": {"context": config["contexts"][n]}} if n in config.get("contexts", {}) else {}),
            }
            for n, status in agents.items()
        ]
        lagging = config.get("lagging", {})
        for n, lag in list(lagging.items()):
            if lag["calls"] > 0 and n not in agents:
                listing.append({"name": n, "agent_status": lag["status"], "agent": config.get("agent_types", {}).get(n, "claude"), "pane_id": lag["pane"]})
                lag["calls"] -= 1
        if lagging:
            (root / "config.json").write_text(json.dumps(config))
        print(
            json.dumps(
                {
                    "id": "cli:agent:list",
                    "result": {"agents": listing, "type": "agent_list"},
                }
            )
        )
        return 0
    if args[:2] == ["agent", "prompt"] and len(args) >= 4:
        # Match `herdr agent prompt --help`: --wait is a flag; timeout
        # takes milliseconds; --until is repeatable with an allowlisted status.
        options = {"--wait": 0, "--timeout": 1, "--until": 1}
        seen = set()
        tokens = iter(args[4:])
        for token in tokens:
            key, equals, inline = token.partition("=")
            if key not in options or key in seen and key != "--until":
                log()
                print("herdr: unknown or repeated option", file=sys.stderr)
                return 2
            seen.add(key)
            if options[key] == 0:
                if equals:
                    log()
                    return 2
                continue
            value = inline if equals else next(tokens, None)
            if (
                value is None
                or (
                    key == "--timeout"
                    and (not value.isascii() or not value.isdecimal())
                )
                or (
                    key == "--until"
                    and value not in {"idle", "working", "blocked", "done", "unknown"}
                )
            ):
                log()
                print("herdr: invalid option value", file=sys.stderr)
                return 2
        name = args[2]
        modes = config.get("prompt", {})
        mode = modes.get(name, modes.get("default", "ok"))
        delivered = mode in ("ok", "deliver_hang", "deliver_fail")
        log()
        exits = config.get("exit", {})
        how = exits.get(name, exits.get("default", "leave"))
        agents = config.get("sessions", {}).get(session) or {}
        if delivered and args[3] == "/exit" and name in agents and how != "stay":
            if how == "leave":
                config.setdefault("pane_screens", {})[pane_of(config, name)] = shell_screen(config)
                config.setdefault("shells", []).append(pane_of(config, name))
                if config.get("agentctl"):
                    config.setdefault("process_starts", {}).pop(
                        str(config["processes"][name]["pid"]), None
                    )
            if how.startswith("swap:"):
                agents[how[5:]] = "working"
                config.setdefault("panes", {})[how[5:]] = pane_of(config, name)
            if config.get("listing_lag") and how == "leave":
                # real herdr lists an agent a little longer than its process lives (CL-184, the deploy lead's claude restart): the next N `agent list` calls still show it
                config.setdefault("lagging", {})[name] = {"calls": int(config["listing_lag"]), "status": agents[name], "pane": pane_of(config, name)}
            del agents[name]
            (root / "config.json").write_text(json.dumps(config))
        if config.get("agentctl") and delivered and args[3] != "/exit":
            hidden = config.get("hidden_sessions", {})
            if name in hidden and not config.get("session_never_listed"):  # CL-183: a codex's session is listed after its first turn (measured on the real herdr)
                config.setdefault("session_ids", {})[name] = hidden.pop(name)
            pane = pane_of(config, name)
            if args[3].startswith("Remember this continuity phrase"):
                phrase = args[3].split(": ", 1)[1].split(". Write", 1)[0]
                config.setdefault("memories", {})[config["session_ids"][name]] = phrase
            elif args[3].startswith("Handover token: "):
                # a kind switch (AG7c): the new session is handed a token and a quoted note
                phrase = args[3].split("Handover token: ", 1)[1].split(". Remember it", 1)[0]
                config.setdefault("memories", {})[config["session_ids"][name]] = phrase
                config.setdefault("received", {})[name] = args[3]
            else:
                phrase = (
                    "lost"
                    if config.get("lose_memory")
                    else config.get("memories", {}).get(
                        config.get("session_ids", {}).get(name), "lost"
                    )
                )
            if " Write a new private JSON file at " in args[3]:
                destination = (
                    args[3]
                    .split(" Write a new private JSON file at ", 1)[1]
                    .split(" containing exactly ", 1)[0]
                )
                body = json.loads(
                    args[3].split(" containing exactly ", 1)[1].split(". Replace", 1)[0]
                )
                if args[3].startswith("Run crewhub --json me inside"):
                    body["principal"] = {
                        "id": config.get("inside_identity", name),
                        "kind": "agent",
                    }
                    if "inside_principal" in config:
                        # CL-184: what the model really wrote for `principal`: `{"$id": 1}` stands for the lane's own id, any other value is written as is
                        body["principal"] = json.loads(json.dumps(config["inside_principal"]).replace('"$name"', json.dumps(name)))
                    body["exitCode"] = config.get("inside_exit", 0)
                elif args[3].startswith("The owner is switching this lane"):
                    body["note"] = config.get("handover_note", "Working on the lane. Next: carry on.")
                else:
                    body["phrase"] = phrase
                mode = (
                    config.get("response_mode")
                    if args[3].startswith("Recall")
                    else config.get("inside_mode")
                    if args[3].startswith("Run crewhub --json me inside")
                    else None
                )
                if mode == "wrong_attempt":
                    body["attemptId"] = "old"
                if mode == "wrong_challenge":
                    body["challenge"] = "old"
                if mode == "malformed":
                    body = "malformed"
                if mode not in ("missing", "no_directory"):
                    Path(destination).parent.mkdir(mode=0o700, exist_ok=True)  # the agent's `mkdir -m 700` (a legacy destination's directory exists already)
                    if mode == "loose_directory":
                        os.chmod(Path(destination).parent, 0o755)
                if mode == "no_directory":
                    mode = "missing"
                if mode == "loose_directory":
                    mode = None
                if mode == "symlink":
                    Path(destination).symlink_to(root / "config.json")
                elif mode != "missing":
                    text = json.dumps(body)
                    if mode == "duplicate_key":  # CL-184: the right challenge LAST, a wrong one first: a parser that lets the last win would pass it
                        text = '{"challenge": "wrong", ' + text[1:]
                    elif mode == "duplicate_nested":
                        text = text.replace('{"id": ', '{"id": "wrong", "id": ', 1)
                    Path(destination).write_text(text)
                    Path(destination).chmod(0o600)
                    if mode == "stale":
                        os.utime(destination, (1, 1))
                    elif mode == "public":
                        Path(destination).chmod(0o644)
                    elif mode == "oversized":
                        Path(destination).write_text("x" * 1025)
                    elif mode == "hardlink":
                        os.link(destination, Path(destination).with_suffix(".linked"))
                config.setdefault("pane_screens", {})[pane] = (
                    args[3] + "\n" + phrase + "\n" + EMPTY_BOX
                )
            (root / "config.json").write_text(json.dumps(config))
        echo = config.get("echo", {}).get(name)
        if delivered and echo in ("typed", "submitted"):
            if echo == "typed":
                config.setdefault("screens", {})[name] = config["templates"][
                    "typed"
                ].replace("{TEXT}", args[3])
            else:
                config.setdefault("screens", {})[name] = config.get("screens", {}).get(
                    "<empty>", ""
                )
                for agents in config.get("sessions", {}).values():
                    if name in agents:
                        agents[name] = "working"
            (root / "config.json").write_text(json.dumps(config))
        delay = config.get("prompt_delay")  # seconds, or {NAME: seconds, "default": seconds}
        if isinstance(delay, dict):
            delay = delay.get(name, delay.get("default", 0))
        if delay:  # a slow prompt: the line is typed during [start, end]
            time.sleep(float(delay))
            with open(root / "calls.jsonl", "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"argv": ["prompt-end", name], "t": time.time()}) + "\n")
        if mode in ("hang", "deliver_hang"):
            time.sleep(HANG_SECONDS)
        if mode in ("fail", "deliver_fail"):
            print("herdr: prompt failed", file=sys.stderr)
            return 1
        return 0
    if args[:2] == ["agent", "read"] and len(args) >= 3:
        log()
        if config.get("read_hang"):
            time.sleep(HANG_SECONDS)
        wrong = read_options(args[3:])
        if wrong is not None:
            print(wrong[1], file=sys.stderr)
            return wrong[0]
        agents = config.get("sessions", {}).get(session)
        if agents is None:
            return not_running("agent:read", session)
        screen = config.get("screens", {}).get(args[2], config.get("default_screen", EMPTY_BOX))
        if screen is None or args[2] not in agents:
            return refuse("agent:read", "agent_not_found", f"agent target {args[2]} not found")
        sys.stdout.write(screen)
        return 0
    if args[:2] == ["agent", "send-keys"] and len(args) == 4:
        log()
        name = args[2]
        if config.get("enter", {}).get(name) == "submit" and args[3] == "enter":
            config.setdefault("screens", {})[name] = config.get("screens", {}).get(
                "<empty>", ""
            )
            if (
                session in config.get("sessions", {})
                and name in config["sessions"][session]
            ):
                config["sessions"][session][name] = "working"
            (root / "config.json").write_text(json.dumps(config))
        return 0
    if args[:2] == ["pane", "read"] and len(args) >= 3:
        log()
        pane = args[2]
        wrong = read_options(args[3:])
        if wrong is not None:
            print(wrong[1], file=sys.stderr)
            return wrong[0]
        if session not in config.get("sessions", {}):
            return not_running("pane:read", session)
        owner = pane_owner(config, session, pane)
        if not known_pane(config, owner, pane):
            return not_found("read", pane)
        screen = config.get("pane_screens", {}).get(pane)
        if screen is None:
            screen = config.get("screens", {}).get(owner, EMPTY_BOX)
        sys.stdout.write("\r\n".join(screen.replace("\r\n", "\n").rstrip("\n").split("\n")))
        return 0
    if args[:2] == ["pane", "process-info"] and args[2:3] == ["--pane"]:
        log()
        pane = args[3]
        if session not in config.get("sessions", {}):
            return not_running("pane:process_info", session)
        owner = pane_owner(config, session, pane)
        if not known_pane(config, owner, pane):
            return refuse("pane:process_info", "pane_not_found", "pane not found")
        process = (
            config.get("processes", {}).get(owner)
            if owner
            else {"argv": ["bash"], "pid": config.get("shell_process_pid", os.getpid())}
        )
        if process is not None and owner and "cwd" not in process and "process_cwd" in config:  # CL-183 F3: herdr's own cwd of an agent's process (the executor reads no /proc of it)
            process = {**process, "cwd": config["process_cwd"]}
        if config.get("process_info_fail") and owner:  # CL-183: the identity read FAILS (herdr answers with an error for the agent's pane)
            return 1
        foreground = [] if process is None else [process]
        if config.get("foreground_extra") and owner:  # CL-183: an UNRELATED process in the foreground next to the agent's
            foreground = [*foreground, {"argv": ["sleep", "1"], "pid": 777, "cwd": "/"}]
        sequence = config.get("process_info_sequence")  # CL-183: a shell still starting up: how many foreground processes each look of a SHELL pane sees (the last stays)
        if sequence and not owner:
            looked = config.setdefault("process_info_looks", {})
            count = sequence[min(looked.get(pane, 0), len(sequence) - 1)]
            looked[pane] = looked.get(pane, 0) + 1
            foreground = ([process] if count else []) + [{"argv": ["starship", "init"], "pid": 4243 + i} for i in range(max(count - 1, 0))]
            (root / "config.json").write_text(json.dumps(config))
        until = config.get("helper_until", {}).get(pane, 0)
        if until and not owner and time.time() < until:  # CL-184: right after a command the prompt's helpers (starship, mise's hook) are a second foreground process of the SHELL for a moment
            foreground = [*foreground, {"argv": ["starship", "prompt"], "pid": 4999, "cwd": "/"}]
        info = {
            "pane_id": pane,
            "foreground_processes": foreground,
            "shell_pid": config.get("pane_pids", {}).get(pane, config.get("shell_process_pid", os.getpid())),
        }
        if config.get("process_info_sentinel"):  # argv, cmdline and cwd that must never leave the reply
            info["foreground_processes"].append(
                {"argv": [config["process_info_sentinel"]], "cmdline": config["process_info_sentinel"], "cwd": "/x", "name": "n", "pid": 1}
            )
        print(json.dumps({"result": {"process_info": info}}))
        return 0
    if args[:2] == ["pane", "run"] and len(args) == 4:
        log()
        screen = shell_screen(config)
        probe = re.search(r"printf 'chl-%s-%s\\n' ([0-9a-f]+) (?:\$\(\(7\*6\)\)|\(math 7\*6\))", args[3])
        if probe is not None:
            blocked = config.get("blocked_screen")  # CL-183: the shell is NOT at its prompt (`read`, a continuation prompt, a here-doc, a pager): it echoes the typed text and prints no answer
            screen = (
                blocked.replace("{typed}", args[3])
                if blocked is not None
                else f"chl-{probe.group(1)}-42\n" + shell_screen(config)
            )
        if args[3] == "crewhub --json me" and not config.get("me_fail"):
            name = next(
                (n for n, p in config.get("panes", {}).items() if p == args[2]), None
            )
            screen = (
                json.dumps({"principal": {"id": name, "kind": "agent"}})
                + "\n"
                + shell_screen(config)
            )
        if config.get("shell_helper_ms"):  # CL-184: see `helper_until` in process-info: AFTER EVERY `pane run` the shell shows a second foreground process for this many milliseconds
            config.setdefault("helper_until", {})[args[2]] = time.time() + config["shell_helper_ms"] / 1000
        config.setdefault("pane_screens", {})[args[2]] = screen
        config.setdefault("environment_commands", {})[args[2]] = args[3]
        (root / "config.json").write_text(json.dumps(config))
        print(json.dumps({"result": {"type": "ok"}}))
        return 0
    if args[:2] == ["agent", "start"]:
        log()
        name = args[2]
        kind = args[args.index("--kind") + 1]
        pane = args[args.index("--pane") + 1]
        if pane not in config.get("shells", []):
            return 1
        start_args = args[args.index("--") + 1 :]
        if config.get("start_blocked_screen"):  # CL-183: an agent that is detected but not ready, sitting at a dialog (codex's trust question): herdr LISTS it (no agent session yet), fails the start, the pane shows the dialog
            config.setdefault("pane_screens", {})[pane] = config["start_blocked_screen"]
            where = config.get("start_blocked_agent_pane", pane)  # a test can put the agent in ANOTHER pane than the one whose screen shows the dialog
            config.setdefault("sessions", {}).setdefault(session, {})[name] = "blocked"
            config.setdefault("agent_types", {})[name] = kind
            config.setdefault("panes", {})[name] = where
            config.setdefault("processes", {})[name] = {
                "argv": config.get("start_blocked_argv", [kind, *start_args]),  # ... or another process than the one we launched
                "pid": config.get("test_process_pid", os.getpid()),
            }
            if pane in config.get("shells", []):
                config["shells"].remove(pane)
            (root / "config.json").write_text(json.dumps(config))
            return 1
        config.setdefault("sessions", {}).setdefault(session, {})[name] = "idle"
        config.setdefault("agent_types", {})[name] = kind
        config.setdefault("panes", {})[name] = pane
        marker = {"codex": "resume", "claude": "--resume", "opencode": "--session"}[kind]
        if marker in start_args:
            resume = start_args[start_args.index(marker) + 1]
            config.setdefault("session_ids", {})[name] = config.get(
                "restart_session_id", resume
            )
        else:
            # A start without a resume id is a fresh session. ASSUMPTION (docs/agents-live-contract.md):
            # the real herdr reports the new session's id in `agent list` once the agent has started.
            config.setdefault("session_ids", {})[name] = config.get(
                "fresh_session_ids", {}
            ).get(kind, f"fresh-{kind}")
        if config.get("hide_session_until_turn") and name in config.get("session_ids", {}):
            config.setdefault("hidden_sessions", {})[name] = config["session_ids"].pop(name)  # `agent_session` is not listed until the agent has had a turn
        config.setdefault("processes", {})[name] = {
            "argv": [kind, *start_args],
            "pid": config.get("test_process_pid", os.getpid()),
        }
        config["shells"].remove(pane)
        if config.get("agentctl"):
            config["agentctl_started"] = True
            config.setdefault("process_starts", {})[
                str(config.get("test_process_pid", os.getpid()))
            ] = 2000
        config.setdefault("pane_screens", {})[pane] = config.get(
            "start_screen", EMPTY_BOX
        )
        (root / "config.json").write_text(json.dumps(config))
        print(json.dumps({"result": {"type": "agent_started"}}))
        return 0
    if args[:2] == ["agent", "rename"] and len(args) == 4:
        log()
        pane, name = args[2:]
        owner = pane_owner(config, session, pane)
        if owner is None:
            return 1
        config["sessions"][session][name] = config["sessions"][session].pop(owner)
        config.setdefault("panes", {})[name] = pane
        for field in ("session_ids", "agent_types", "processes"):
            if owner in config.get(field, {}):
                config[field][name] = config[field].pop(owner)
        (root / "config.json").write_text(json.dumps(config))
        print(json.dumps({"result": {"type": "agent_renamed"}}))
        return 0
    if args[:2] == ["agent", "get"] and len(args) == 3:
        log()
        name = args[2]
        agents = config.get("sessions", {}).get(session)
        if agents is None:
            return not_running("agent:get", session)
        if name not in agents:
            return refuse("agent:get", "agent_not_found", f"agent target {name} not found")
        info = {
            "name": name,
            "pane_id": pane_of(config, name),
            "agent": config["agent_types"][name],
        }
        if config.get("bad_nameplate"):
            info["name"] = "another-agent"
        print(json.dumps({"result": {"agent": info}}))
        return 0
    if args[:2] == ["pane", "get"] and len(args) == 3:
        log()
        pane = args[2]
        if session not in config.get("sessions", {}):
            return not_running("pane:get", session)
        owner = pane_owner(config, session, pane)
        if owner is None and pane not in config.get("shells", []):
            return not_found("get", pane)
        info = {"pane_id": pane}  # a pane without an agent has no `agent` key
        if owner:
            info["agent"] = config.get("agent_types", {}).get(owner, "claude")
        if config.get("agentctl") and config.get("bad_pane"):
            info["pane_id"] = "w1:wrong"
        print(json.dumps({"id": "cli:pane:get", "result": {"pane": info, "type": "pane_info"}}))
        return 0
    if args[:2] == ["pane", "close"] and len(args) == 3:
        log()
        pane = args[2]
        mode = config.get("pane_close", "ok")
        if mode == "hang":
            time.sleep(HANG_SECONDS)
        if mode == "fail":
            return refuse("pane:close", "internal", "cannot close the pane")
        owner = pane_owner(config, session, pane)
        if owner is None and pane not in config.get("shells", []):
            return not_found("close", pane)
        if owner is not None:
            del config["sessions"][session][owner]
        config["shells"] = [p for p in config.get("shells", []) if p != pane]
        config.setdefault("closed", []).append(pane)
        (root / "config.json").write_text(json.dumps(config))
        print(json.dumps({"id": "cli:pane:close", "result": {"type": "ok"}}))
        return 0
    if args[:2] == ["pane", "list"]:
        log()
        rest = args[2:]
        wanted = rest[1] if rest[:1] == ["--workspace"] and len(rest) == 2 else None
        if rest and wanted is None:
            print(f"unknown option: {rest[0]}", file=sys.stderr)
            return 2
        if session not in config.get("sessions", {}):
            return not_running("pane:list", session)
        every = all_panes(config, session)
        if wanted is not None and wanted not in {p.split(":")[0] for p in every}:
            return refuse("pane:list", "workspace_not_found", f"workspace {wanted} not found")
        panes = [pane_entry(p, config) for p in every if wanted is None or p.split(":")[0] == wanted]
        print(json.dumps({"id": "cli:pane:list", "result": {"type": "pane_list", "panes": panes}}))
        return 0
    if args[:2] == ["workspace", "create"]:
        return make_workspace(args, config, session, root, log)
    if args[:2] == ["pane", "split"] or args[:2] == ["tab", "create"]:
        return make_pane(args, config, session, root, log)
    print("fake_herdr: unsupported arguments", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
