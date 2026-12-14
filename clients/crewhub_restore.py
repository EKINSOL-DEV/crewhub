#!/usr/bin/env python3
"""Stdlib-only validator for the rehearsal (`--dry-run`) of the two CL-55 restore entrypoints.

It reads and checks; it runs nothing: no herdr call, no subprocess, no write (T77). The restore itself
is the bash of the host scripts. The existing AG4a CLI owns every export/marker/ledger read.
"""
import argparse
import hashlib
import functools
import json
import os
import re
import runpy
import shlex
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

ID = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
PANE = r"w[0-9A-Za-z]{1,6}:p[0-9A-Za-z]{1,8}"  # a herdr pane id (CL-211), as ids.PANE_ID_PATTERN without the anchors (`require` fullmatches)
MODEL = ID + r"(?:\[1m\])?"
# CL-665: an effort is what a lane can hold: one word of 1 to 16 lower-case letters (mirrors
# agent_validation.LANE_EFFORT_RE, the lanes' column; this helper stays stdlib-only, a test holds the two equal)
EFFORT = r"[a-z]{1,16}"

# agent_validation.ENV_KEYS, its derived export keys, and the two keys used by
# today's real plugin-panes.tsv. This deploy helper deliberately stays stdlib-only.
# CL-744: CODEX_HOME, a codex lane's own home (derived from the lane's program folder), is a path like the account's folder.
# CL-770: OPENCODE_CONFIG_DIR, an opencode lane's own settings folder (derived the same way). Both program folders are judged by the start's own
# folder judge (`PROGRAM_DIR_KEYS`), never by the looser path check of the other path keys.
ENV_KEYS = ("INBOX_TARGET", "CONTROL_CENTER_DIR", "CREWHUB_SOCKET",
            "CLAUDE_CONFIG_DIR", "CREWHUB_AGENT", "CODEX_HOME", "OPENCODE_CONFIG_DIR", "PAGESPEED_DATA", "PAGESPEED_RUN")
ENV_PATH_KEYS = ("CONTROL_CENTER_DIR", "CLAUDE_CONFIG_DIR", "CODEX_HOME", "OPENCODE_CONFIG_DIR", "PAGESPEED_DATA")
PROGRAM_DIR_KEYS = {"CODEX_HOME": "codex", "OPENCODE_CONFIG_DIR": "opencode"}  # the key -> the kind the judge is asked about
# Mirrors agent_validation.key_like and textsafe.has_key without API dependencies.
VENDOR_KEY = re.compile(r"(?:^|[^A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr][_][A-Za-z0-9]+|github[_]pat[_]|lin[_]api[_]|xox[abprs]-|AKIA[0-9A-Z]{12,})")
TOKEN_RUN = re.compile(r"[A-Za-z0-9_-]{32,}")


def key_like(value: str) -> bool:
    return bool(re.search(r"chl[_][A-Za-z0-9_-]{8,}", value) or VENDOR_KEY.search(value)) or any(
        re.search(r"[0-9]", run) and re.search(r"[A-Za-z]", run)
        for run in TOKEN_RUN.findall(value)
    )


# Host roots: the user's home (deployment data lies under it) and the runtime directory for this uid.
PATH_ROOTS = (str(Path.home()), f"/run/user/{os.getuid()}")
SEGMENT = re.compile(r"^[A-Za-z0-9._-]{1,48}$")


def safe_segment(value: str) -> bool:
    return bool(SEGMENT.fullmatch(value) and value not in (".", "..")
                and not key_like(value)
                and not (len(value) >= 20 and re.search(r"[A-Z]", value)
                         and re.search(r"[a-z]", value) and re.search(r"[0-9]", value)))


def path_shape(value: str) -> bool:
    return bool(len(value) <= 255 and value.startswith("/")
                and any(value == root or value.startswith(root + "/") for root in PATH_ROOTS)
                and all(safe_segment(part) for part in value.split("/")[1:]))


@functools.lru_cache(maxsize=1)
def client() -> dict[str, Any]:
    return runpy.run_path(os.environ.get("CHL_RESTORE_MODULE", str(Path(__file__).with_name("crewhub.py"))))


def path_info(value: str) -> os.stat_result | None:
    if not path_shape(value):
        return None
    cli = client()
    try:
        # Reuse AG4a's descriptor walk, refusing symlinks in every component.
        try:
            fd, _ = cli["existing_dir"](value)
            try: info = os.fstat(fd)
            finally: os.close(fd)
        except cli["CliError"]:
            fd, _ = cli["existing_dir"](str(Path(value).parent))
            try: info = os.stat(Path(value).name, dir_fd=fd, follow_symlinks=False)
            finally: os.close(fd)
        if info.st_uid == os.getuid() and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISSOCK(info.st_mode)):
            return info
    except (OSError, cli["CliError"]):
        pass
    return None


def absolute_path(value: str) -> bool:
    return path_info(value) is not None


def socket_value(value: str) -> bool:
    """`CREWHUB_SOCKET` (CL-177): a path that ends in `.sock` and has the shape of every other path here. The leaf is judged WITHOUT following a link. One that EXISTS must be a
    socket of ours (no file, directory, FIFO or link, a dangling link included). One that is MISSING is accepted, because the API creates it when it starts: the API is stopped
    during a cutover and is not up yet at boot, so the restore must not need it. A missing socket is fine only when its PARENT directory is a real directory that is ours,
    that others cannot write and that has no link on its way (the descriptor walk every path here uses), and whose whole route passes the shared host route check
    (`hostpath.check_route`, CL-154/CL-169: the list of its kind, `/run/user/<uid>` or the home's)."""
    if not (value.endswith(".sock") and Path(value).name != ".sock" and path_shape(value)):  # a name with a stem
        return False
    cli = client()
    parent = Path(value).parent
    try:
        fd, _ = cli["existing_dir"](str(parent))  # no link on the way, ours, not writable by others
    except (OSError, cli["CliError"]):
        return False
    try:
        try:
            leaf = os.stat(Path(value).name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            leaf = None
        except OSError:
            return False
    finally:
        os.close(fd)
    if leaf is not None:  # it exists: it must be a socket of ours, nothing else
        return bool(stat.S_ISSOCK(leaf.st_mode) and leaf.st_uid == os.getuid())
    hostpath = cli["hostpath"]
    system = hostpath.RUNTIME_USERNS_DIRS if str(parent) == f"/run/user/{os.getuid()}" or str(parent).startswith(f"/run/user/{os.getuid()}/") else hostpath.HOME_USERNS_DIRS
    try:
        hostpath.check_route(parent, system, include_self=True)
    except hostpath.Refused:
        return False
    return True


def member(value: str, names: set[str]) -> bool:
    return bool(re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value) and value in names)


def argument_value(value: str, names: set[str]) -> bool:
    return bool(not key_like(value) and (absolute_path(value) or member(value, names) or re.fullmatch(r"[0-9]{1,4}", value)))


# Today's real PAGESPEED_RUN resolves to a system executable under /usr/bin.
EXEC_ROOTS = ("/usr/bin",)


def executable(value: str) -> bool:
    if not value.startswith("/") and not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value):
        return False
    found = value if value.startswith("/") else shutil.which(value)
    if not found:
        return False
    target = os.path.realpath(found)
    if not any(target.startswith(root + "/") for root in EXEC_ROOTS):
        return False
    try:
        info = os.stat(target, follow_symlinks=False)
        return bool(stat.S_ISREG(info.st_mode) and info.st_mode & 0o111
                    and info.st_uid in (0, os.getuid()) and not info.st_mode & 0o022)
    except OSError:
        return False


def environment_value(key: str, value: str, names: set[str]) -> bool:
    if key_like(value):
        return False
    if key in PROGRAM_DIR_KEYS:  # CL-744 (Sol r1 on #1721, P1 4), CL-770: the start's own folder judge, never the looser path check below
        return client()["refuse_program_dir"](PROGRAM_DIR_KEYS[key], value) is None
    if key in ENV_PATH_KEYS:
        return absolute_path(value)
    if key == "CREWHUB_SOCKET":
        return socket_value(value)
    if key in ("INBOX_TARGET", "CREWHUB_AGENT"):
        return member(value, names)
    if key == "PAGESPEED_RUN":
        argv = tokens(value)
        if not argv or len(argv) > 16 or not executable(argv[0]):
            return False
        for arg in argv[1:]:
            if key_like(arg): return False
            if re.fullmatch(r"--?[a-z][a-z0-9-]*", arg): continue
            flag, sep, val = arg.partition("=")
            if sep and re.fullmatch(r"--?[a-z][a-z0-9-]*", flag):
                if argument_value(val, names): continue
                return False
            if not argument_value(arg, names): return False
        return True
    return False


class Refused(ValueError):
    pass


class BadEffort(Refused):
    """CL-679: a lane's effort that is not one word of lower-case letters: THAT row is skipped (loudly), the others are restored."""


def effort_word(value: str) -> str:
    """CL-679: the effort, checked against the lanes' shape right before it goes into the argv (the database's own check is not trusted alone)."""
    if not re.fullmatch(EFFORT, value):
        raise BadEffort("the effort is not one word of lower-case letters (a-z, 1 to 16)")
    return value


def require(pattern: str, value: str, field: str) -> str:
    if not re.fullmatch(pattern, value):
        raise Refused(f"invalid {field}")
    return value


def tokens(text: str) -> list[str]:
    if any(c in text for c in "$`;&|<>\\\n\r\x00"):
        raise Refused("shell expansion or control characters refused")
    try:
        return shlex.split(text)
    except ValueError:
        raise Refused("invalid argument quoting") from None


def environment(text: str, names: set[str] | None = None) -> list[str]:
    names = names or set()
    if text in ("", "-"):
        return []
    values = text.split(";")
    seen: set[str] = set()
    for item in values:
        key, sep, value = item.partition("=")
        # Only echo an allowlisted key; unknown input may itself be a credential.
        label = key if key in ENV_KEYS else "unknown key"
        try:
            valid = sep and key in ENV_KEYS and key not in seen and environment_value(key, value, names)
        except Refused:
            valid = False
        if not valid:
            raise Refused(f"invalid environment ({label})")
        seen.add(key)
    return values


def plugin_args(text: str, names: set[str]) -> list[str]:
    args = tokens(text)
    seen: set[str] = set()
    index = 0
    while index < len(args):
        flag = args[index]
        if flag not in ("--cwd", "--env", "--workspace") or flag in seen and flag != "--env" or index + 1 == len(args):
            raise Refused("unsupported plugin argument")
        value = args[index + 1]
        if flag == "--cwd" and not absolute_path(value): raise Refused("invalid plugin cwd")
        if flag == "--workspace": require(r"w[A-Za-z0-9]+", value, "workspace")
        if flag == "--env": environment(value, names)
        seen.add(flag)
        index += 2
    return args


# CL-782: each program's question switch in its argv (the API's `agent_validation.QUESTION_SWITCH`; a test holds the two equal). The export writes it on every claude
# and codex row; a row without it is still restored (a refused row is a lane that does not come back), but the rehearsal NAMES it. opencode's switch is a pane variable.
QUESTION_SWITCH = {"claude": ("--disallowedTools", "AskUserQuestion"), "codex": ("--disable", "default_mode_request_user_input")}


def without_switch(row: dict[str, Any]) -> bool:
    """An agent row whose argv lacks its program's question switch (claude, codex; never opencode, whose switch is not an argument)."""
    switch = list(QUESTION_SWITCH.get(row["kind"], ()))
    args = row["args"]
    return bool(switch) and not any(args[i:i + 2] == switch for i in range(len(args) - 1))


def agent_args(kind: str, text: str, resume: str) -> list[str]:
    """The argv after `--`, built from FIXED pieces: each flag is the allowlist's own word, each value one the pattern fullmatched; the effort is
    `effort_word` right before it is placed (claude `--effort <word>`, codex `-c model_reasoning_effort=<word>`).
    A bad effort is REMEMBERED, not raised, while every other check of the argv runs (an unknown or repeated flag, a flag without its value, a missing
    model, the resume id: each refuses as before); its slot holds a placeholder that never leaves this function. Only when the effort is the argv's
    ONLY fault is `BadEffort` raised, and then no argv is returned at all (CL-679, outside review r1 P1)."""
    args = tokens(text)
    out: list[str] = []
    bad: list[BadEffort] = []

    def effort(word: str) -> str:
        try:
            return effort_word(word)
        except BadEffort as exc:
            bad.append(exc)
            return ""  # the placeholder: the argv is never returned when `bad` holds a fault
    if kind == "codex" and args[:1] == ["resume"]:
        if len(args) < 2: raise Refused("missing resume id")
        out += ["resume", require(ID, args[1], "resume id")]
        index = 2
    else: index = 0
    # CL-772: each program's question switch is accepted with its ONE value (crewhub's start adds it; `crewhub.CLAUDE_NO_QUESTION`, `CODEX_NO_QUESTION`): a row that carries it is not refused
    flags = {"claude": {"--model": MODEL, "--effort": None, "--permission-mode": "default|bypassPermissions", "--disallowedTools": "AskUserQuestion"},
             "codex": {"-m": MODEL, "-a": "never", "-s": "workspace-write", "-c": None, "--disable": "default_mode_request_user_input"},
             "opencode": {"--model": r"[A-Za-z0-9_./:-]+", "--session": ID}}[kind]
    seen: set[str] = set()
    while index < len(args):
        flag = args[index]
        if kind == "claude" and flag == "--dangerously-skip-permissions":
            out.append("--dangerously-skip-permissions")
            index += 1
            continue
        if flag not in flags or flag in seen or index + 1 == len(args):
            raise Refused("unsupported agent argument")
        fixed = next(known for known in flags if known == flag)  # the allowlist's own word, never the file's
        value = args[index + 1]
        if fixed == "--effort":
            out += [fixed, effort(value)]
        elif fixed == "-c":
            key, sep, word = value.partition("=")
            if key != "model_reasoning_effort" or not sep:
                raise Refused("invalid agent argument value")
            out += [fixed, "model_reasoning_effort=" + effort(word)]
        else:
            out += [fixed, require(flags[fixed], value, "agent argument value")]
        seen.add(flag)
        index += 2
    if not ({"-m"} if kind == "codex" else {"--model"}) <= seen:
        raise Refused("missing model")
    if kind == "claude" and resume not in ("", "-"):
        out.extend(("--resume", require(ID, resume, "resume id")))
    if bad:
        raise bad[0]
    return out


def parse(text: str, mode: str, *, agent_names: set[str] | None = None,
          skipped: list[tuple[int, str, str]] | None = None) -> list[dict[str, Any]]:
    """`skipped` (CL-679): when given, an agent row whose effort is not one word of lower-case letters is SKIPPED and named there (row number, lane
    name, reason), and every other row is parsed as before; without it such a row refuses the whole parse, as any other refusal does."""
    names = agent_names or set()
    if mode == "agent":
        names = {cols[1] for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")
                 for cols in [line.split("\t")] if len(cols) >= 2 and re.fullmatch(ID, cols[1])}
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if any(ord(c) < 32 and c != "\t" for c in line):
            raise Refused(f"row {number}: control character")
        cols = line.split("\t")  # preserves every empty column
        bad_effort: BadEffort | None = None
        try:
            if mode == "plugin":
                # Seven fields; accept omitted empty extra or a final empty terminator.
                if len(cols) == 8 and cols[-1] == "": cols.pop()
                if len(cols) == 6: cols.append("")
                if len(cols) != 7: raise Refused("invalid column count")
                session, plugin, entrypoint, pane, direction, match, extra = cols
                require(ID, plugin, "plugin")
                require(ID, entrypoint, "entrypoint")
                require("right|down", direction, "direction")
                if match: require(r"[A-Za-z0-9_. /:-]+", match, "match")
                args = plugin_args(extra, names)
                row = dict(plugin=plugin, entrypoint=entrypoint, direction=direction, match=match, args=args)
            else:
                if not 7 <= len(cols) <= 9: raise Refused("invalid column count")
                cols += [""] * (9 - len(cols))
                session, name, kind, pane, cwd, resume, extra, env, recover = cols
                require(ID, name, "name")
                require("claude|codex|opencode", kind, "kind")
                if not absolute_path(cwd): raise Refused("invalid cwd")
                if resume not in ("", "-"): require(ID, resume, "resume id")
                if recover not in ("", "-"): require(r"split " + PANE + r" (?:right|down)", recover, "recover")
                try:
                    args = agent_args(kind, extra, resume)
                except BadEffort as exc:  # remembered: the rest of the row is checked first (CL-679, outside review r1 P1)
                    args, bad_effort = [], exc
                row = dict(name=name, kind=kind, cwd=cwd, args=args, env=environment(env, names), recover=recover)
            require(ID, session, "session")
            require(PANE, pane, "pane")
            if bad_effort is not None:  # the row's ONLY fault: skipped (or refused without a skip list), never restored
                raise bad_effort
            rows.append(dict(row, session=session, pane=pane))
        except BadEffort as exc:
            if skipped is None:
                raise Refused(f"row {number}: {exc}") from None
            skipped.append((number, cols[1], str(exc)))
        except Refused as exc:
            raise Refused(f"row {number}: {exc}") from None
    return rows


def rehearse(agent_text: str, plugin_text: str) -> tuple[list[dict[str, Any]], list[tuple[int, str, str]], list[dict[str, Any]]]:
    """The agent rows (a row whose ONLY fault is its effort is skipped and named, CL-679), the skipped ones, and the plugin rows. A skipped lane is
    still a lane of the file (it passed every other check): a plugin pane that names it is judged as before."""
    skipped: list[tuple[int, str, str]] = []
    agents = parse(agent_text, "agent", skipped=skipped)
    plugins = parse(plugin_text, "plugin", agent_names={row["name"] for row in agents} | {name for _, name, _ in skipped})
    return agents, skipped, plugins


def main() -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--mode", choices=("agent", "plugin"), required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("session", nargs="?", default="all")
    args = parser.parse_args()
    if not args.dry_run:
        # The executor was removed (T77): the host scripts restore, this file only validates.
        print("restore refused: only --dry-run is supported", file=sys.stderr)
        return 2
    cli = client()
    dirs = cli["ExportDirs"](argparse.Namespace(cfg_dir=os.environ.get("CHL_RESTORE_CFG_DIR"), ops_dir=os.environ.get("CHL_RESTORE_OPS_DIR")))
    try:
        generation, wrong = cli["verify_export"](dirs)
        if wrong: raise Refused("verify-export refused")
        agent_text = (cli["read_regular"](dirs.cfg_fd, "agents.tsv", dirs.cfg / "agents.tsv") or b"").decode()
        plugin_raw = cli["read_regular"](dirs.cfg_fd, "plugin-panes.tsv", dirs.cfg / "plugin-panes.tsv")
        if plugin_raw is None: raise Refused("plugin-panes.tsv is missing")
        plugin_checksum = hashlib.sha256(plugin_raw).hexdigest()
        selected = os.environ.get("CHL_RESTORE_GENERATION")
        if selected:
            fd, manifest, payloads = cli["read_bundle"](dirs, cli["checked_generation"](selected))
            try:
                if manifest.get("pluginChecksum") != plugin_checksum: raise Refused("plugin-panes.tsv changed since export")
                sums = manifest.get("installed", manifest["files"])
                for name, payload in payloads.items():
                    local_fd, path = dirs.home(name)
                    base = cli["read_regular"](local_fd, name, path) or b""
                    data = cli["splice_export"](base, payload, manifest["sources"][name], name) if manifest["v"] == 2 else payload
                    if cli["sha256_hex"](data) != sums[name]: raise Refused("bundle checksum mismatch")
                    if name == "agents.tsv": agent_text = data.decode()
                print(json.dumps(dict(generation=selected, checksums=sums, pluginChecksum=plugin_checksum), sort_keys=True))
            finally: os.close(fd)
        elif generation:
            marker = cli["read_json"](dirs.cfg_fd, cli["EXPORT_MARKER"], dirs.cfg / cli["EXPORT_MARKER"])
            if not marker or marker.get("pluginChecksum") != plugin_checksum: raise Refused("plugin-panes.tsv has no verified rehearsal binding")
        agents, skipped, plugins = rehearse(agent_text, plugin_raw.decode())
        for number, name, reason in skipped:  # CL-679: loud, and it does not stop the other rows
            print(f"restore dry-run: SKIPPED row {number} ({name}): {reason}", file=sys.stderr)
        for row in agents if args.mode == "agent" else []:  # CL-782: loud, and the row is still restored
            if without_switch(row) and args.session in ("all", row["session"]):
                print(f"restore dry-run: NO QUESTION SWITCH {row['session']}/{row['name']} ({row['kind']}): its arguments lack {' '.join(QUESTION_SWITCH[row['kind']])}", file=sys.stderr)
        rows = agents if args.mode == "agent" else plugins
        for row in rows:
            if args.session in ("all", row["session"]): print("restore dry-run: " + row["session"] + "/" + row.get("name", row.get("plugin", "")))
        print("restore dry-run passed; no API or herdr calls")
        return 0
    finally: dirs.close()


def refusal_text(exc: BaseException) -> str:
    """One plain line from a refusal of the shared client (CL-161): control characters gone, nothing key-like or longer than a line is repeated."""
    text = " ".join("".join(c if c.isprintable() else " " for c in str(exc)).split())[:200]
    return "unknown reason" if not text or key_like(text) else text


def entrypoint() -> int:
    try:
        return main()
    except OSError:
        print("restore refused: unknown: filesystem failed", file=sys.stderr)
    except ValueError as exc:
        print("restore refused: " + str(exc), file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - only the client's own refusal type is told; anything else is a real bug and keeps its traceback
        try:
            refused = isinstance(exc, client()["CliError"])
        except Exception:  # noqa: BLE001 - the client could not be loaded: nothing to say about its errors
            refused = False
        if not refused:
            raise
        print("restore refused: " + refusal_text(exc), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(entrypoint())
