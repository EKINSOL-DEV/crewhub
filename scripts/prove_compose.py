#!/usr/bin/env python3
"""Proof that a fresh clone runs with Compose: compose.yaml + compose.local.yaml + an env file made from .env.local.example.

    scripts/prove-compose.sh [<port>]

NOT part of check.sh: it BUILDS images and STARTS containers. Run it through your own job wrapper, and never on a machine whose
`crewhub-loops` Compose project you care about without reading this file first.

Docker must be LOCAL: the endpoint of the Docker context in use (`docker context inspect`), and `DOCKER_HOST` when it is set,
must be a `unix://` socket, because the temporary folder and the port are checked on this machine. Every docker call runs with
the same environment: the caller's, without its `COMPOSE_*` and `CHL_*` variables (a shell variable would win over the env file);
once the endpoint is checked, `DOCKER_HOST` is that socket and `DOCKER_CONTEXT` is removed (it would outrank `DOCKER_HOST`).

What it does, in ONE new temporary folder (`mktemp -d`, printed at the start; removed after PROOF PASSED, kept for reading
after a failure):
- clones the repository at its HEAD commit (`git clone --no-local`; uncommitted changes are NOT in the proof);
- writes `compose.env` from `.env.local.example`: a free loopback port (the argument, default 18791; a busy one is refused),
  `CHL_STATE_HOME` and `CHL_AGENT_HOME` inside the temporary folder, a throwaway owner id, origins only on that port;
- makes `state/`, `uploads/` and `run/` under `CHL_STATE_HOME`.
It refuses to run as root, and on Linux unless the caller's uid is 1000 (the containers run as uid 1000 and write those folders).

The project name is new for every run, `crewhub-prove-compose-<8 hex>`, and printed at the start (to find what a run left
behind). Anything already carrying that name is refused: a Compose project of it (`docker compose ls -a`), and an image, a
network or a volume with the label `com.docker.compose.project=<project>` (a project that left no container is not in
`compose ls`), or an image named `<project>-*`, intermediate images included (`leftovers`). Every Compose call goes through `Run.compose()`: always that
`--project-name`, `--project-directory <clone>`, `--env-file <temporary folder>/compose.env` and both files of the clone.
Before any build, `compose config --format json` must show (`judge_config`): the project name; exactly one published port,
`127.0.0.1:<port>`; every bind source inside the temporary folder; no service with its own `image`, `container_name` or
`build.tags`; every top-level network and volume named `<project>_...`, none `external`, no volume with `driver_opts` or a
driver other than `local`; and no name that starts with `crewhub-loops`.

Then `build`, `up -d`, and at most WAIT_S seconds for: `/api/health` answering `ok: true`, the web `/` 200, and an anonymous
`GET /api/auth/me` 401. The last line is `PROOF PASSED` or `PROOF FAILED: <reason>`; exit 0 only on PROOF PASSED.

Always at the end (also on Ctrl-C or SIGTERM), once anything was built or started, in processes of their own session (a
terminal's Ctrl-C does not reach them): on a failure FIRST the api and web logs and `docker inspect` of their containers
(state, exit code, health log) into a 0600 file in the temporary folder, whose path is printed; then `down -v --rmi local` of
this project, with the same files. When that `down` fails, the exact command to run by hand is printed and the run fails.
Nothing is pruned or removed by pattern.

After PROOF PASSED the temporary folder (the clone and the state folders, some 40 MB) is removed: only the exact path this run
made. When that removal fails, the last line still starts with PROOF PASSED and names the folder to remove by hand. After a
failure it stays, with failure.txt when the project was started.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import shutil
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
PROJECT_PREFIX = "crewhub-prove-compose"
FORBIDDEN_PREFIX = "crewhub-loops"
LABEL = "com.docker.compose.project"  # Compose puts it on what a project makes: containers, built images, networks, volumes
DEFAULT_PORT = 18791
WAIT_S = 180
BUILD_TIMEOUT_S = 3600
STEP_TIMEOUT_S = 300
# The first path parts the api refuses in CHL_AGENT_HOME: a copy of SYSTEM_DIRS in
# services/api/src/crewhub_loops/domain/agent_validation.py (validate_agent_home); keep the two in step.
API_REFUSED_HOME_ROOTS = frozenset({"etc", "usr", "bin", "sbin", "lib", "lib64", "boot", "dev", "proc", "sys", "run", "root", "var"})


class Failed(Exception):
    """A step that did not hold: its sentence is the PROOF FAILED reason."""


def new_project() -> str:
    return f"{PROJECT_PREFIX}-{secrets.token_hex(4)}"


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
        if "image" in service:
            problems.append(f"{service_name} names its own image {service['image']!r}")
        if "container_name" in service:
            problems.append(f"{service_name} names its own container {service['container_name']!r}")
        if (service.get("build") or {}).get("tags"):
            problems.append(f"{service_name} adds build tags {service['build']['tags']}")
    for section in ("networks", "volumes"):
        for key, item in (config.get(section) or {}).items():
            item = item or {}
            name = str(item.get("name", ""))
            names.append(name)
            if item.get("external"):
                problems.append(f"the {section[:-1]} {key} is external")
            if not name.startswith(f"{project}_"):
                problems.append(f"the {section[:-1]} {key} is named {name!r}, outside the project")
            if section == "volumes" and (item.get("driver_opts") or item.get("driver", "local") != "local"):
                problems.append(f"the volume {key} sets a driver or driver_opts")
    if published != [f"127.0.0.1:{port}"]:
        problems.append(f"the published ports are {published}, not only 127.0.0.1:{port}")
    taken = sorted({n for n in names if n.startswith(FORBIDDEN_PREFIX)})
    if taken:
        problems.append(f"these names start with {FORBIDDEN_PREFIX}: {', '.join(taken)}")
    return problems


def refused_home_root(folder: str) -> str | None:
    """The first part of `folder` when the api would refuse a CHL_AGENT_HOME under it, else None."""
    first = folder.lstrip("/").split("/", 1)[0]
    return first if first in API_REFUSED_HOME_ROOTS else None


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


class Files:
    """Every file operation of a run, in one place (a test puts a fake in `FILES`)."""

    def mkdtemp(self) -> str:
        return os.path.realpath(tempfile.mkdtemp(prefix=f"{PROJECT_PREFIX}."))

    def makedirs(self, path: str) -> None:
        os.makedirs(path, mode=0o700)

    def read_text(self, path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    def write_text(self, path: str, text: str) -> None:
        Path(path).write_text(text, encoding="utf-8")

    def write_private(self, path: str, text: str) -> None:
        """A new file, 0600; an existing one is refused."""
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            out.write(text)

    def rmtree(self, path: str) -> None:
        shutil.rmtree(path)


FILES = Files()


def clean_env() -> dict[str, str]:
    """The environment of EVERY docker call: the caller's, without `COMPOSE_*` and `CHL_*`."""
    return {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "CHL_"))}


class Run:
    def __init__(self, folder: str, port: int, project: str) -> None:
        self.folder = folder
        self.port = port
        self.project = project
        self.clone = os.path.join(folder, "clone")
        self.env_file = os.path.join(folder, "compose.env")
        self.env = clean_env()
        self.started = False

    def compose_argv(self, *args: str) -> list[str]:
        return [
            "docker", "compose", "--project-name", self.project, "--project-directory", self.clone, "--env-file", self.env_file,
            "-f", os.path.join(self.clone, "compose.yaml"), "-f", os.path.join(self.clone, "compose.local.yaml"), *args,
        ]  # fmt: skip

    def docker(self, argv: list[str], timeout: int = STEP_TIMEOUT_S, own_session: bool = False) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603
            argv, env=self.env, capture_output=True, text=True, timeout=timeout, check=False, start_new_session=own_session
        )

    def compose(
        self, *args: str, timeout: int = STEP_TIMEOUT_S, check: bool = True, own_session: bool = False
    ) -> subprocess.CompletedProcess[str]:
        """THE one way to call Compose: the project, the directory, the env file and both files, every time."""
        done = self.docker(self.compose_argv(*args), timeout=timeout, own_session=own_session)
        if check and done.returncode != 0:
            raise Failed(f"compose {args[0]} exited {done.returncode}: {done.stderr.strip()[-400:]}")
        return done


def leftovers(run: Run) -> list[str]:
    """What already carries this run's project name: a Compose project, an image, a network or a volume. Read only."""
    found: list[str] = []
    listed = run.docker(["docker", "compose", "ls", "-a", "--format", "json"])
    if listed.returncode != 0:
        raise Failed(f"docker compose ls exited {listed.returncode}: {listed.stderr.strip()[-400:]}")
    if any(p.get("Name") == run.project for p in json.loads(listed.stdout or "[]")):
        found.append(f"a Compose project {run.project}")
    queries = {
        # an image by its label or by Compose's default name; --all: also an intermediate (untagged) one
        "image": [
            ["docker", "image", "ls", "--all", "--quiet", "--no-trunc", "--filter", f"label={LABEL}={run.project}"],
            ["docker", "image", "ls", "--all", "--quiet", "--no-trunc", "--filter", f"reference={run.project}-*"],
        ],
        "network": [["docker", "network", "ls", "--quiet", "--no-trunc", "--filter", f"label={LABEL}={run.project}"]],
        "volume": [["docker", "volume", "ls", "--quiet", "--filter", f"label={LABEL}={run.project}"]],
    }  # fmt: skip
    for kind, argvs in queries.items():
        ids: set[str] = set()  # an image found by both queries counts once
        for argv in argvs:
            done = run.docker(argv)
            if done.returncode != 0:
                raise Failed(f"docker {kind} ls exited {done.returncode}: {done.stderr.strip()[-400:]}")
            ids.update(done.stdout.split())
        if ids:
            found.append(f"{len(ids)} {kind}(s) of {run.project}")
    return found


def remove_folder(folder: str) -> str | None:
    """Remove the temporary folder this run made (that exact path); None when it is gone, else why not."""
    if not os.path.basename(folder).startswith(f"{PROJECT_PREFIX}."):
        return f"{folder} is not a folder this proof made"
    try:
        FILES.rmtree(folder)
    except OSError as error:
        return f"{type(error).__name__}: {error}"
    return None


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
    logs = run.compose("logs", "--no-color", "api", "web", check=False, own_session=True)
    text = "== compose logs api web\n" + logs.stdout + logs.stderr
    ids = run.compose("ps", "-a", "-q", "api", "web", check=False, own_session=True).stdout.split()
    if ids:
        inspect = run.docker(["docker", "inspect", "--format", "{{.Name}} {{json .State}}", *ids], own_session=True)
        text += "== docker inspect (state, exit code, health log)\n" + inspect.stdout + inspect.stderr
    FILES.write_private(path, text)
    print(f"the logs and the containers' state are in {path}")


def _stop(signum: int, _frame: object) -> None:
    raise Failed(f"stopped by signal {signum}")


def require_local_docker(run: Run) -> None:
    """The daemon must be this machine's: a unix socket, from DOCKER_HOST when it is set and from the context in use."""
    host = run.env.get("DOCKER_HOST")
    if host is not None and not host.startswith("unix://"):
        raise Failed(f"DOCKER_HOST is {host!r}: this proof runs only against a local docker (unix://)")
    endpoint = run.docker(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"])
    if endpoint.returncode != 0:
        raise Failed(f"docker context inspect exited {endpoint.returncode}: {endpoint.stderr.strip()[-400:]}")
    if not endpoint.stdout.strip().startswith("unix://"):
        raise Failed(f"the docker context in use points at {endpoint.stdout.strip()!r}, not a local unix:// socket")
    run.env["DOCKER_HOST"] = endpoint.stdout.strip()  # every later call uses this verified socket, whatever the context does
    run.env.pop("DOCKER_CONTEXT", None)  # it outranks DOCKER_HOST: a retargeted context must not move a later call


def prove(run: Run) -> None:
    require_local_docker(run)
    if os.geteuid() == 0:
        raise Failed("refusing to run as root")
    if sys.platform.startswith("linux") and os.getuid() != 1000:
        raise Failed(f"the containers run as uid 1000 and write the state folders; run this as uid 1000 (you are {os.getuid()})")
    if _port_busy(run.port):
        raise Failed(f"127.0.0.1:{run.port} is busy: give a free port as the argument")
    refused = refused_home_root(run.folder)
    if refused is not None:
        raise Failed(
            f"the temporary folder {run.folder} is under {refused}, which the api refuses as a home; set TMPDIR to a folder under your home"
        )
    found = leftovers(run)
    if found:
        raise Failed(f"already there: {', '.join(found)}; look at them and remove them yourself first")
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603,S607
    subprocess.run(["git", "clone", "--quiet", "--no-local", str(ROOT), run.clone], check=True)  # noqa: S603,S607
    subprocess.run(["git", "-C", run.clone, "checkout", "--quiet", "--detach", head], check=True)  # noqa: S603,S607
    state_home = os.path.join(run.folder, "state-home")
    for sub in ("state", "uploads", "run"):
        FILES.makedirs(os.path.join(state_home, sub))
    values = {
        "CHL_STATE_HOME": state_home,
        "CHL_HTTP_PORT": str(run.port),
        "CHL_ALLOWED_HOSTS": "127.0.0.1,localhost,api",
        "CHL_ALLOWED_ORIGINS": f"http://127.0.0.1:{run.port}",
        "CHL_OWNER_USER_ID": f"prove-owner-{secrets.token_hex(4)}",
        "CHL_AGENT_HOME": os.path.join(run.folder, "home"),
        "CHL_DEFAULT_THEME": "system",
    }
    example = FILES.read_text(os.path.join(run.clone, ".env.local.example"))
    FILES.write_text(run.env_file, env_text(example, values))
    rendered = json.loads(run.compose("config", "--format", "json").stdout)
    problems = judge_config(rendered, run.project, run.port, run.folder)
    if problems:
        raise Failed("the configuration is refused: " + "; ".join(problems))
    print(f"config ok: project {run.project}, only 127.0.0.1:{run.port}, every bind inside {run.folder}")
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


def take_down(run: Run) -> str | None:
    """`down -v --rmi local` of this project; None when it worked, else why (the exact command to run by hand is printed)."""
    reason: str | None = None
    try:
        down = run.compose("down", "-v", "--rmi", "local", check=False, own_session=True)
        if down.returncode != 0:
            reason = f"compose down exited {down.returncode}: {down.stderr.strip()[-400:]}"
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        reason = f"compose down did not finish: {type(error).__name__}: {error}"
    if reason is not None:
        print(reason)
        print("take the project down by hand:")
        print("  " + shlex.join(run.compose_argv("down", "-v", "--rmi", "local")))
    return reason


def main(argv: list[str]) -> int:
    port = DEFAULT_PORT
    if argv:
        if not argv[0].isdigit() or not 1024 <= int(argv[0]) <= 65535 or len(argv) > 1:
            print("usage: scripts/prove-compose.sh [<port 1024-65535>]")
            return 2
        port = int(argv[0])
    folder = FILES.mkdtemp()
    run = Run(folder, port, new_project())
    print(f"project: {run.project}")
    print(f"temporary folder: {folder}")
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
            down_failure: str | None = None
            try:
                if failure is not None:
                    try:
                        _save_failure(run)
                    except Exception as error:  # noqa: BLE001 - the take-down below must run whatever went wrong here
                        print(f"could not save the logs: {type(error).__name__}: {error}")
            finally:
                down_failure = take_down(run)
            failure = failure or down_failure
    if failure is not None:
        print(f"PROOF FAILED: {failure}")
        return 1
    not_removed = remove_folder(folder)
    if not_removed is not None:
        print(f"PROOF PASSED; the temporary folder was not removed ({not_removed}): remove {folder} by hand")
        return 0
    print("PROOF PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
