#!/usr/bin/env python3
"""Proof that a fresh clone runs with Compose: compose.yaml + compose.local.yaml + an env file made from .env.local.example.

    scripts/prove-compose.sh [<port>]

NOT part of check.sh: it BUILDS images and STARTS containers. Run it through your own job wrapper, and never on a machine whose
`crewhub-loops` Compose project you care about without reading this file first.

What it does, in ONE new temporary folder (`mktemp -d`, printed at the start and left in place for reading):
- clones the repository at its HEAD commit (`git clone --no-local`; uncommitted changes are NOT in the proof);
- writes `compose.env` from `.env.local.example`: a free loopback port (the argument, default 18791; a busy one is refused),
  `CHL_STATE_HOME` and `CHL_AGENT_HOME` inside the temporary folder, a throwaway owner id, origins only on that port;
- makes `state/`, `uploads/` and `run/` under `CHL_STATE_HOME`.
It refuses to run as root, and on Linux unless the caller's uid is 1000 (the containers run as uid 1000 and write those folders).

Every Compose call goes through `compose()`: always `--project-name crewhub-prove-compose`, `--project-directory <clone>`,
`--env-file <temporary folder>/compose.env` and both files of the clone, with every `COMPOSE_*` and `CHL_*` variable of the caller's
shell removed (a shell variable would win over the env file). An existing project of that name is refused (another run, or one
left behind: look at it, then `down` it yourself). Before any build, `compose config --format json` must show: the project
name, exactly one published port `127.0.0.1:<port>`, every bind source inside the temporary folder, and no project, volume,
network, image or container name that starts with `crewhub-loops`.

Then `build`, `up -d`, and at most WAIT_S seconds for: `/api/health` answering `ok: true`, the web `/` 200, and an anonymous
`GET /api/auth/me` 401. The last line is `PROOF PASSED` or `PROOF FAILED: <reason>`; exit 0 only on PROOF PASSED.

Always at the end (also on Ctrl-C or SIGTERM), once anything was built or started: on a failure FIRST the api and web logs and
`docker inspect` of their containers (state, exit code, health log) into a 0600 file in the temporary folder, whose path is
printed; then `down -v --rmi local` of this project, with the same files. Nothing is pruned or removed by pattern.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PROJECT = "crewhub-prove-compose"
FORBIDDEN_PREFIX = "crewhub-loops"
DEFAULT_PORT = 18791
WAIT_S = 180
BUILD_TIMEOUT_S = 3600
STEP_TIMEOUT_S = 300


class Failed(Exception):
    """A step that did not hold: its sentence is the PROOF FAILED reason."""


def _inside(path: str, folder: str) -> bool:
    real = os.path.realpath(path)
    return os.path.commonpath([real, folder]) == folder


def judge_config(config: dict[str, Any], project: str, port: int, folder: str) -> list[str]:
    """Every reason the rendered configuration may not run; empty when it may. `folder` is the real path of the temporary folder."""
    problems: list[str] = []
    if config.get("name") != project:
        problems.append(f"the project is {config.get('name')!r}, not {project!r}")
    published: list[str] = []
    names: list[str] = [str(config.get("name", ""))]
    for service_name, service in (config.get("services") or {}).items():
        for entry in service.get("ports") or []:
            published.append(f"{entry.get('host_ip', '')}:{entry.get('published', '')}")
        for volume in service.get("volumes") or []:
            if volume.get("type") == "bind" and not _inside(str(volume.get("source", "")), folder):
                problems.append(f"{service_name} binds {volume.get('source')!r}, outside the temporary folder")
        names += [str(service.get("image", "")), str(service.get("container_name", ""))]
    for section in ("volumes", "networks"):
        for key, item in (config.get(section) or {}).items():
            names += [str(key), str((item or {}).get("name", ""))]
    if published != [f"127.0.0.1:{port}"]:
        problems.append(f"the published ports are {published}, not only 127.0.0.1:{port}")
    taken = sorted({n for n in names if n.startswith(FORBIDDEN_PREFIX)})
    if taken:
        problems.append(f"these names start with {FORBIDDEN_PREFIX}: {', '.join(taken)}")
    return problems


def env_text(example: str, values: dict[str, str]) -> str:
    """`.env.local.example` with `values` put in: a key's line is replaced, a missing key is added at the end."""
    lines: list[str] = []
    done: set[str] = set()
    for line in example.splitlines():
        key = line.split("=", 1)[0].strip()
        if "=" in line and not line.lstrip().startswith("#") and key in values:
            lines.append(f"{key}={values[key]}")
            done.add(key)
        else:
            lines.append(line)
    lines += [f"{key}={value}" for key, value in values.items() if key not in done]
    return "\n".join(lines) + "\n"


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "CHL_"))}


class Run:
    def __init__(self, folder: str, port: int) -> None:
        self.folder = folder
        self.port = port
        self.clone = os.path.join(folder, "clone")
        self.env_file = os.path.join(folder, "compose.env")
        self.started = False

    def compose(self, *args: str, timeout: int = STEP_TIMEOUT_S, check: bool = True) -> subprocess.CompletedProcess[str]:
        """THE one way to call Compose: the project, the directory, the env file and both files, every time."""
        argv = [
            "docker", "compose", "--project-name", PROJECT, "--project-directory", self.clone, "--env-file", self.env_file,
            "-f", os.path.join(self.clone, "compose.yaml"), "-f", os.path.join(self.clone, "compose.local.yaml"), *args,
        ]  # fmt: skip
        done = subprocess.run(argv, env=_clean_env(), capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
        if check and done.returncode != 0:
            raise Failed(f"compose {args[0]} exited {done.returncode}: {done.stderr.strip()[-400:]}")
        return done


def _port_busy(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def _get(url: str) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=5) as answer:  # noqa: S310 - a loopback URL of this proof
            return answer.status, answer.read()
    except urllib.error.HTTPError as error:
        return error.code, b""


def _ready(port: int) -> str | None:
    """None when all three answers are right, else what is still wrong."""
    base = f"http://127.0.0.1:{port}"
    try:
        status, body = _get(f"{base}/api/health")
        if status != 200 or json.loads(body or b"{}").get("ok") is not True:
            return f"/api/health answered {status}"
        status, _ = _get(f"{base}/")
        if status != 200:
            return f"the web / answered {status}"
        status, _ = _get(f"{base}/api/auth/me")
        if status != 401:
            return f"an anonymous /api/auth/me answered {status}, not 401"
    except (OSError, ValueError) as error:
        return f"no answer yet ({type(error).__name__})"
    return None


def _save_failure(run: Run) -> None:
    path = os.path.join(run.folder, "failure.txt")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        logs = run.compose("logs", "--no-color", "api", "web", check=False)
        out.write("== compose logs api web\n" + logs.stdout + logs.stderr)
        ids = run.compose("ps", "-a", "-q", "api", "web", check=False).stdout.split()
        if ids:
            inspect = subprocess.run(  # noqa: S603
                ["docker", "inspect", "--format", "{{.Name}} {{json .State}}", *ids],
                env=_clean_env(), capture_output=True, text=True, timeout=STEP_TIMEOUT_S, check=False,
            )  # fmt: skip
            out.write("== docker inspect (state, exit code, health log)\n" + inspect.stdout + inspect.stderr)
    print(f"the logs and the containers' state are in {path}")


def _stop(signum: int, _frame: object) -> None:
    raise Failed(f"stopped by signal {signum}")


def prove(run: Run) -> None:
    if os.geteuid() == 0:
        raise Failed("refusing to run as root")
    if sys.platform.startswith("linux") and os.getuid() != 1000:
        raise Failed(f"the containers run as uid 1000 and write the state folders; run this as uid 1000 (you are {os.getuid()})")
    if _port_busy(run.port):
        raise Failed(f"127.0.0.1:{run.port} is busy: give a free port as the argument")
    listed = subprocess.run(  # noqa: S603
        ["docker", "compose", "ls", "-a", "--format", "json"], env=_clean_env(), capture_output=True, text=True,
        timeout=STEP_TIMEOUT_S, check=False,
    )  # fmt: skip
    if listed.returncode != 0:
        raise Failed(f"docker compose ls exited {listed.returncode}: {listed.stderr.strip()[-400:]}")
    if any(p.get("Name") == PROJECT for p in json.loads(listed.stdout or "[]")):
        raise Failed(f"a Compose project {PROJECT} exists already: look at it and take it down yourself first")
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603,S607
    subprocess.run(["git", "clone", "--quiet", "--no-local", str(ROOT), run.clone], check=True)  # noqa: S603,S607
    subprocess.run(["git", "-C", run.clone, "checkout", "--quiet", "--detach", head], check=True)  # noqa: S603,S607
    state_home = os.path.join(run.folder, "state-home")
    for sub in ("state", "uploads", "run"):
        os.makedirs(os.path.join(state_home, sub), mode=0o700)
    values = {
        "CHL_STATE_HOME": state_home,
        "CHL_HTTP_PORT": str(run.port),
        "CHL_ALLOWED_HOSTS": "127.0.0.1,localhost,api",
        "CHL_ALLOWED_ORIGINS": f"http://127.0.0.1:{run.port}",
        "CHL_OWNER_USER_ID": f"prove-owner-{secrets.token_hex(4)}",
        "CHL_AGENT_HOME": os.path.join(run.folder, "home"),
        "CHL_DEFAULT_THEME": "system",
    }
    example = Path(run.clone, ".env.local.example").read_text(encoding="utf-8")
    Path(run.env_file).write_text(env_text(example, values), encoding="utf-8")
    rendered = json.loads(run.compose("config", "--format", "json").stdout)
    problems = judge_config(rendered, PROJECT, run.port, run.folder)
    if problems:
        raise Failed("the configuration is refused: " + "; ".join(problems))
    print(f"config ok: project {PROJECT}, only 127.0.0.1:{run.port}, every bind inside {run.folder}")
    run.started = True  # from here on the end takes the project down
    run.compose("build", timeout=BUILD_TIMEOUT_S)
    run.compose("up", "-d")
    deadline = time.monotonic() + WAIT_S
    wrong = _ready(run.port)
    while wrong is not None:
        if time.monotonic() > deadline:
            raise Failed(f"not ready within {WAIT_S} s: {wrong}")
        time.sleep(2)
        wrong = _ready(run.port)


def main(argv: list[str]) -> int:
    port = DEFAULT_PORT
    if argv:
        if not argv[0].isdigit() or not 1024 <= int(argv[0]) <= 65535 or len(argv) > 1:
            print("usage: scripts/prove-compose.sh [<port 1024-65535>]")
            return 2
        port = int(argv[0])
    folder = os.path.realpath(tempfile.mkdtemp(prefix="crewhub-prove-compose."))
    print(f"temporary folder: {folder}")
    run = Run(folder, port)
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    failure: str | None = None
    try:
        prove(run)
    except Failed as error:
        failure = str(error)
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        failure = f"{type(error).__name__}: {error}"
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if run.started:
            if failure is not None:
                try:
                    _save_failure(run)
                except (subprocess.SubprocessError, OSError) as error:
                    print(f"could not save the logs: {error}")
            down = run.compose("down", "-v", "--rmi", "local", check=False)
            if down.returncode != 0:
                failure = failure or f"compose down exited {down.returncode}"
                print(f"compose down exited {down.returncode}: {down.stderr.strip()[-400:]}")
    if failure is not None:
        print(f"PROOF FAILED: {failure}")
        return 1
    print("PROOF PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
