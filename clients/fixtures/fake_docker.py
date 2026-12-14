#!/usr/bin/env python3
"""fake_docker: a stand-in for the `docker compose` calls of the host CLI (CL-43 O1c): `compose version --short`,
`[--context default] compose [-p P] [--env-file F] [--project-directory D] [-f F]... ps [--all] --format json` and `compose ... logs [--no-color] [--tail N]
[--follow] [SERVICE]`. Anything else exits 1 like an unknown command (the usage on stdout, the error on stderr).

Put a `docker` wrapper for this file on PATH. State lives in `$FAKE_DOCKER_DIR/config.json`:

    {"version": "5.5.1",
     "projects": {"crewhub-1a2b3c4d": {"services": [{"Service": "api", "State": "running", "Health": "healthy"}],
                                       "labelled": true, "logs": {"api": ["a line"], "web": []}}},
     "ps": "ok" | "array" | "fail" | "hang", "logs": "ok" | "fail"}

`calls.jsonl` gets one line per call: {"argv": [...], "compose_env": [the COMPOSE_* variables it was started with]}. Shapes follow the real docker compose 5.5.1 (no contract test pins them now: the one
that did is gone): `ps --format json` is one JSON object per line (a JSON array
with `"ps": "array"`, as older compose prints), empty and exit 0 for a project that does not exist; a missing
`-f` file (`compose file "<f>" is invalid: open <f>: ...`) or env file (`couldn't find env file: <f>`) exits 1 with a
message on stderr, and `ps`/`logs` of a project name alone work without any `-f` (the real compose finds it); `logs` lines are `<service>-1  | <text>`; an unknown
service exits 1 with `no such service: <name>`.

The install phase (CL-43 O1b PR2) adds `compose ... up -d [--build]` (the project gets its two services, running, with the
install label of the `-f` override; a detached process then answers `/api/health` and `/api/setup/status` on the
`CHL_HTTP_PORT` of the env file, as the published port would; `"up": "fail"` makes it fail) and `compose ... exec -T api
crewhub-setup-token` (prints the code of `"setup_token"`, or exits 3 when `"setup_open": false`). `"healthy": false` makes
the health route answer 503. Only what the installer calls: nothing else is simulated.

CL-43 O9a adds `compose ... stop` (the services go `exited` and the web port stops answering) and `compose ... down [--volumes]
[--rmi local]` (the project is gone). `"up_sequence": [{...}, ...]` merges its first item into the config at each `up` and drops it (so a
test says "the first start is unhealthy, the second is healthy"). `"gate": {"verb": "up"}` makes that verb write `gate.reached` and wait
until `gate.open` exists: the test kills the host CLI at that exact point.

CL-43 O9a PR B (update): `compose ... build` (a no-op that logs, `"gate": {"verb": "build"}` works too) and per-RELEASE behaviour: the release a call
is about is the `<tag>` of its `-f .../releases/<tag>/compose.yaml`; `"releases": {"<tag>": {...}}` in the config says what it does:
`"build": "fail"` (the build exits 1, nothing started); `"up": "fail"` (before the migration) or `"start_fail"` (after it); `"migrate":
{"user_version": N, "sql": ["..."]}` (a successful `up` runs the statements on `<CHL_STATE_HOME>/state/crewhub.db` and sets `user_version`: the
fake of "the migrations ran"); `"max_user_version": N` (the newest schema it knows: started on a newer database the health route answers 503);
`"healthy": false` (503). Each `up` appends `{"release": tag, "user_version": <the database's at that moment>}` to `ups.jsonl`.

IMAGES (O9a outside review round 1): `config["images"]` maps an image reference (`<project>-api:latest`) to the release it was built from. `compose build` and
`up --build` point `<project>-<service>:latest` at the release of their `-f` files; `docker tag SRC DST` copies a mapping (exit 1 when SRC is unknown);
`docker image inspect --format F REF` exits 0 when the reference is known. An `up` runs the images `latest` points to (the release of those, not of the
`-f` files, decides what the container does: migration, health, schema it knows): the rig that proves an old image never meets a newer database.
`"stop": "fail"` makes `compose stop` exit 1 after it stopped the api only (a half-stopped project).
"""

import json
import os
import sys
import time
from pathlib import Path

SERVICES = ("api", "web")


def state_dir() -> Path:
    """The CLI hands a process only an allowlisted environment, so `FAKE_DOCKER_DIR` does not arrive: the test box puts
    this fake first on a PATH of its own, with its `fake` directory next to that `bin`."""
    if "FAKE_DOCKER_DIR" in os.environ:
        return Path(os.environ["FAKE_DOCKER_DIR"])
    return Path(os.environ["PATH"].split(os.pathsep)[0]).parent / "fake"


def load() -> dict:
    path = state_dir() / "config.json"
    return json.loads(path.read_text()) if path.exists() else {}


def log_call(argv: list[str]) -> None:
    with (state_dir() / "calls.jsonl").open("a") as handle:
        handle.write(json.dumps({"argv": argv, "compose_env": sorted(k for k in os.environ if k.startswith("COMPOSE_"))}) + "\n")


def full_id(project: str, service: str) -> str:
    import hashlib

    return hashlib.sha256(f"{project}/{service}".encode()).hexdigest()


def container_labels(project: str, service: dict, state: dict, label: str | None) -> dict:
    """The label map of one container: what compose puts on it, plus the install label an override file sets (unless the
    project is `"labelled": false`); a service's `"LabelsMap"` replaces the whole map (for a foreign container)."""
    if "LabelsMap" in service:
        return dict(service["LabelsMap"])
    labels = {"com.docker.compose.project": project, "com.docker.compose.service": service["Service"]}
    if label and state.get("labelled", True):
        labels["com.ekinsol.crewhub.install"] = label
    return labels


def install_label(files: list[str]) -> str | None:
    """The install id a compose override file among `-f` puts on the services, as compose would apply it."""
    import re

    for name in files:
        found = re.search(r'com\.ekinsol\.crewhub\.install: "([0-9a-f]+)"', Path(name).read_text())
        if found:
            return found.group(1)
    return None


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    sys.exit(1)


def inspect(config: dict, args: list[str]) -> None:
    """`docker inspect --format '{{.Id}}{{"\\t"}}{{json .Config.Labels}}' ID...`: one line per container, its full id, a TAB
    and its labels as a JSON object; an id nothing matches is `error: no such object: <id>` (exit 1), as the real docker
    answers (the containers are the ones `ps` lists, matched by id prefix)."""
    fmt = '{{.Id}}{{"\\t"}}{{json .Config.Labels}}'
    if args[:2] != ["--format", fmt] or len(args) < 3:
        fail("this fake only prints --format '{{.Id}}{{\"\\t\"}}{{json .Config.Labels}}'")
    known = {}
    for project, state in config.get("projects", {}).items():
        for s in state.get("services", []):
            known[full_id(project, s["Service"])] = (project, s, state)
    for ident in args[2:]:
        match = next((full for full in known if full.startswith(ident)), None)
        if match is None:
            print()  # the real docker prints an empty line on stdout before the error
            fail(f"error: no such object: {ident}")
        project, s, state = known[match]
        print(match + "\t" + json.dumps(container_labels(project, s, state, state.get("install_id"))))


def save(config: dict) -> None:
    path = state_dir() / "config.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(config))
    tmp.replace(path)


def read_env_file(path: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in Path(path).read_text().splitlines() if path else []:
        if line.strip() and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


def serve(port: int) -> None:
    """The stand-in for the containers' web port: `/api/health` and `/api/setup/status`, on 127.0.0.1 only. Started by `up`
    (a detached process), as the real containers would publish the port; the test kills it."""
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            cfg = load()
            if self.path == "/api/health":
                body = {"ok": cfg.get("healthy", True), "version": cfg.get("app_version", "0.1.0")}
            elif self.path == "/api/setup/status":
                body = {"needsSetup": cfg.get("setup_open", True)}
            else:
                self.send_response(404)
                self.end_headers()
                return
            data = json.dumps(body).encode()
            self.send_response(200 if (self.path != "/api/health" or cfg.get("healthy", True)) else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def stop_server() -> None:
    pidfile = state_dir() / "server.pid"
    if pidfile.exists():
        try:
            os.kill(int(pidfile.read_text()), 9)
        except (OSError, ValueError):
            pass
        pidfile.unlink(missing_ok=True)
        time.sleep(0.1)


def wait_at_gate(config: dict, verb: str) -> None:
    gate = config.get("gate")
    if gate and gate.get("verb") == verb:
        (state_dir() / "gate.reached").write_text(verb)
        while not (state_dir() / "gate.open").exists():
            time.sleep(0.05)


def release_of(files: list[str]) -> str | None:
    """The tag of the `-f .../releases/<tag>/compose.yaml` of a call (None for `current`, which the box's install uses)."""
    for name in files:
        parts = Path(name).parts
        if len(parts) >= 3 and parts[-3] == "releases" and parts[-1] == "compose.yaml":
            return parts[-2]
    return None


def override_images(files: list[str]) -> dict[str, str]:
    """`service -> image` of an images override among the `-f` files (the host CLI names `<project>-<service>:rel-<tag>` for every start and build)."""
    import re

    found: dict[str, str] = {}
    for name in files:
        for service, ref in re.findall(r"^  (api|web):\n    image: (\S+)$", Path(name).read_text(), re.M):
            found[service] = ref
    return found


def database_version(env_file: str | None) -> tuple[Path | None, int | None]:
    home = read_env_file(env_file).get("CHL_STATE_HOME")
    path = Path(home) / "state" / "crewhub.db" if home else None
    if path is None or not path.exists():
        return path, None
    import sqlite3

    conn = sqlite3.connect(path)
    try:
        return path, int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def run_release_up(config: dict, tag: str | None, env_file: str | None) -> tuple[bool, str | None]:
    """What `up` of the release whose IMAGES start does to the database and to the health route; returns (the health route is ok, a failure message)."""
    rel = config.get("releases", {}).get(tag or "", {})
    path, seen = database_version(env_file)
    with (state_dir() / "ups.jsonl").open("a") as handle:
        handle.write(json.dumps({"release": tag, "user_version": seen}) + "\n")
    if rel.get("up") == "fail":
        return False, "Error response from daemon: the fake `up` of this release fails before its migration"
    ahead = rel.get("max_user_version") is not None and seen is not None and seen > rel["max_user_version"]
    migrate = rel.get("migrate")
    if migrate and path is not None and not ahead and (seen or 0) < int(migrate["user_version"]):  # (a migration that ran is not run again)
        import sqlite3

        conn = sqlite3.connect(path)
        try:
            for statement in migrate.get("sql", []):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {int(migrate['user_version'])}")
            conn.commit()
        finally:
            conn.close()
    if rel.get("damage_snapshots") and path is not None:  # a snapshot that cannot be read back (the state directory is the `state` one's parent)
        for tar in (path.parent.parent / "backup").glob("pre-*/*.tar"):
            tar.write_bytes(b"not a tar")
    if rel.get("up") == "start_fail":
        return False, "Error response from daemon: the fake `up` of this release fails after its migration"
    config["healthy"] = bool(rel.get("healthy", True)) and not ahead
    save(config)
    return True, None


def start_server(port: int) -> None:
    import socket
    import subprocess

    pidfile = state_dir() / "server.pid"
    if pidfile.exists():
        try:
            os.kill(int(pidfile.read_text()), 0)
            return
        except (OSError, ValueError):
            pass
    proc = subprocess.Popen([sys.executable, __file__, "--serve", str(port)], env={**os.environ, "FAKE_DOCKER_DIR": str(state_dir())}, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
    pidfile.write_text(str(proc.pid))
    try:  # CL-215: a test run records the server (pid and start time) so that it is ended even if the test's own finalizer never runs
        # CL-760: this fake lives in clients/fixtures/ (out of a release); procreg.py stays in clients/, the folder above
        clients_dir = str(Path(__file__).resolve().parents[1])
        if clients_dir not in sys.path:
            sys.path.insert(0, clients_dir)
        import procreg

        procreg.record(proc.pid, f"fake_docker.py --serve {port}")
    except Exception:  # noqa: BLE001 - the fake must work without a test run around it
        pass
    deadline = time.monotonic() + 60  # the END STATE is "it answers"; the 60 s is only a bound for a server that is dead (a loaded machine starts python slowly)
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            if proc.poll() is not None:
                fail("the fake web port did not start: its server exited")
            time.sleep(0.05)
    fail("the fake web port did not start")


def hosts_enroll(config: dict, rest: list[str]) -> int:
    """`crewhub-hosts enroll --label L --digest-stdin [--local]` (CL-105), the messages and exit codes of `auth/hosts.py` (no golden test pins them
    to the real CLI now). State: `hosts` = {label: {"id": "hs_...", "local": bool, "keys": {digest: revoked}}}.
    `"enroll": "down"` answers like a stopped api service: `docker compose exec` exits 1 (nothing read), the same code as the server's own refusals."""
    if config.get("enroll") == "down":
        print("service \"api\" is not running", file=sys.stderr)
        return 1
    if len(rest) < 3 or rest[0] != "--label" or "--digest-stdin" not in rest[2:] or set(rest[2:]) - {"--digest-stdin", "--local"}:
        print("usage: crewhub-hosts enroll --label LABEL --digest-stdin [--local]", file=sys.stderr)
        return 2
    label, local = rest[1], "--local" in rest
    digest = sys.stdin.read(256).strip().lower()
    if len(digest) != 64 or set(digest) - set("0123456789abcdef"):
        print("error: the digest must be 64 hexadecimal characters (sha256 of the key)", file=sys.stderr)
        return 1
    fingerprint = digest[:12]
    hosts = config.setdefault("hosts", {})
    for name, entry in hosts.items():
        if digest in entry["keys"]:
            if entry["keys"][digest]:
                print(f"error: key {fingerprint} was revoked; make a new key", file=sys.stderr)
                return 1
            if name != label:
                print("error: this key is already enrolled under another label", file=sys.stderr)
                return 1
            print(f"already enrolled host {entry['id']} (key {fingerprint})")
            return 0
    entry = hosts.get(label)
    if entry is not None:
        if any(not revoked for revoked in entry["keys"].values()):
            print(f"error: a host called {label!r} has a live key: revoke it first (Settings)", file=sys.stderr)
            return 1
        if local and not entry["local"]:
            print(f"error: host {label!r} is not the local host", file=sys.stderr)
            return 1
    else:
        if local and any(h["local"] for h in hosts.values()):
            print("error: the local host is already enrolled", file=sys.stderr)
            return 1
        entry = hosts[label] = {"id": "hs_" + "0" * 12, "local": local, "keys": {}}
    entry["keys"][digest] = False
    save(config)
    print(f"enrolled host {entry['id']} (key {fingerprint})")
    return 0


def main(argv: list[str]) -> None:
    if argv[:1] == ["--serve"]:
        serve(int(argv[1]))
        return
    config = load()
    log_call(argv)
    if argv[:1] == ["--context"] and len(argv) > 1:  # accepted and ignored: `compose version` ignores it too
        argv = argv[2:]
    if argv[:1] == ["inspect"]:
        inspect(config, argv[1:])
        return
    if argv[:2] == ["image", "inspect"]:
        if config.get("image_inspect") == "error":
            fail("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?")
        if argv[-1] in config.get("images", {}):
            print("sha256:" + "0" * 64)
            return
        fail(f"Error response from daemon: No such image: {argv[-1]}")
    if argv[:1] == ["tag"] and len(argv) == 3:
        images = config.setdefault("images", {})
        if argv[1] not in images:
            fail(f"Error response from daemon: No such image: {argv[1]}")
        images[argv[2]] = images[argv[1]]
        save(config)
        return
    if argv[:1] == ["ps"]:  # docker ps -a --filter label=com.docker.compose.project=P --format '{{.ID}}\t{{.Names}}'
        wanted = next((a.split("=", 2)[2] for a in argv if a.startswith("label=com.docker.compose.project=")), None)
        if wanted is None:
            fail("this fake only lists the containers of one compose project (--filter label=com.docker.compose.project=P)")
        for s in config.get("projects", {}).get(wanted, {}).get("services", []):
            print(f"{full_id(wanted, s['Service'])[:12]}\t{wanted}-{s['Service']}-1")
        return
    if argv[:1] != ["compose"]:
        fail(f"docker: '{argv[0] if argv else ''}' is not a docker command")
    rest = argv[1:]
    if rest[:2] == ["version", "--short"]:
        print(config.get("version", "5.5.1"))
        return
    project, env_file, files = None, None, []
    i = 0
    while i < len(rest) and rest[i].startswith("-"):
        if rest[i] in ("-p", "--project-name") and i + 1 < len(rest):
            project, i = rest[i + 1], i + 2
        elif rest[i] == "--project-directory" and i + 1 < len(rest):
            i += 2  # accepted and ignored, as the real ps does with absolute -f paths
        elif rest[i] == "--env-file" and i + 1 < len(rest):
            env_file, i = rest[i + 1], i + 2
        elif rest[i] in ("-f", "--file") and i + 1 < len(rest):
            files.append(rest[i + 1])
            i += 2
        else:
            fail(f"unknown flag: {rest[i]}")
    for name in files:
        if not Path(name).is_file():
            fail(f'compose file "{name}" is invalid: open {name}: no such file or directory')
    if env_file is not None and not Path(env_file).is_file():
        fail(f"couldn't find env file: {env_file}")
    command, args = (rest[i], rest[i + 1 :]) if i < len(rest) else ("", [])
    state = config.get("projects", {}).get(project or "", {})
    if command == "ps":
        mode = config.get("ps", "ok")
        if mode == "fail":
            fail("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?")
        if mode == "hang":
            time.sleep(120)
        if args[-2:] != ["--format", "json"]:
            fail("this fake only prints --format json")
        label = install_label(files)
        rows = [{"ID": full_id(project, s["Service"])[:12], "Name": f"{project}-{s['Service']}-1", "Project": project,
                 "State": "running", "Health": "", "ExitCode": 0, "Image": f"{project}-{s['Service']}", "Publishers": [],
                 "Labels": ",".join(f"{k}={v}" for k, v in container_labels(project, s, state, label).items()),
                 **{k: v for k, v in s.items() if k != "LabelsMap"}}
                for s in state.get("services", [])]  # fmt: skip
        if mode == "array":
            print(json.dumps(rows) if rows else "[]")
        else:
            for row in rows:
                print(json.dumps(row))
        return
    if command == "stop":
        wait_at_gate(config, "stop")
        if project in config.get("projects", {}):
            for s in config["projects"][project]["services"]:
                if config.get("stop") == "fail" and s["Service"] != "api":
                    continue  # a half-stopped project: the web service is still running
                s["State"] = "exited"
            save(config)
        if config.get("stop") == "fail":
            fail("Error response from daemon: the fake `stop` fails after it stopped the api")
        stop_server()
        print(f"fake stop: {project}")
        return
    if command == "down":
        wait_at_gate(config, "down")
        config.get("projects", {}).pop(project or "", None)
        save(config)
        stop_server()
        print(f"fake down: {project}")
        return
    if command == "build":
        wait_at_gate(config, "build")
        if config.get("releases", {}).get(release_of(files) or "", {}).get("build") == "fail":
            fail("failed to solve: the fake build of this release fails")
        named = override_images(files)
        for name in SERVICES:
            config.setdefault("images", {})[named.get(name, f"{project}-{name}:latest")] = release_of(files)
        save(config)
        print(f"fake build: {project} {release_of(files)}")
        return
    if command == "up":
        wait_at_gate(config, "up")
        if config.get("up_sequence"):
            config.update(config["up_sequence"].pop(0))
            save(config)
        if config.get("up") == "fail":
            fail("Error response from daemon: the fake `up` fails on request")
        images = config.setdefault("images", {})
        named = override_images(files)
        if "--build" in args or any(named.get(n, f"{project}-{n}:latest") not in images for n in SERVICES):
            for name in SERVICES:  # (compose builds an image that is missing, from the release of its -f files, and names it as the file says)
                ref = named.get(name, f"{project}-{name}:latest")
                if "--build" in args or ref not in images:
                    images[ref] = release_of(files)
            save(config)
        if "releases" in config or (state_dir() / "ups.jsonl").exists():
            done, message = run_release_up(config, images[named.get("api", f"{project}-api:latest")], env_file)
            if not done:
                fail(message or "up failed")
        label = install_label(files)
        port = read_env_file(env_file).get("CHL_HTTP_PORT")
        if port and config.get("serve", True) and not (state_dir() / "server.pid").exists():
            import socket

            probe = socket.socket()
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # (a port a stopped container just left is not "allocated")
            try:  # publishing the port: busy means the real docker fails exactly like this
                probe.bind(("127.0.0.1", int(port)))
            except OSError:
                fail(f"Error response from daemon: Bind for 127.0.0.1:{port} failed: port is already allocated")
            finally:
                probe.close()
        existing = config.get("projects", {}).get(project or "", {})
        config.setdefault("projects", {})[project or ""] = {
            **existing, "install_id": label, "services": [
                {"Service": "api", "State": "running", "Health": "healthy"}, {"Service": "web", "State": "running"}],
        }  # fmt: skip
        save(config)
        if port and config.get("serve", True):
            start_server(int(port))
        print(f"fake up: {project}")
        return
    if command == "exec":
        if args[:4] == ["-T", "api", "crewhub-agents", "register"] and len(args) == 6 and args[5] == "--digest-stdin":
            # CL-43 O6c: `crewhub-agents register NAME --digest-stdin`. The digest is read from stdin (never an argument) and kept in
            # `registered` of the state, per agent; `"register": "fail"` answers like the real CLI for an unknown agent (exit 1).
            digest = sys.stdin.read(129).strip()
            if config.get("register") == "fail" or len(digest) != 64 or set(digest) - set("0123456789abcdef"):
                print("error: unknown agent or a digest that is not sha256 hex", file=sys.stderr)
                sys.exit(1)
            config.setdefault("registered", {}).setdefault(args[4], [])
            if digest not in config["registered"][args[4]]:
                config["registered"][args[4]].append(digest)
            save(config)
            print(f"registered key {digest[:12]} for {args[4]}")
            return
        if args[:4] == ["-T", "api", "crewhub-hosts", "enroll"]:
            sys.exit(hosts_enroll(config, args[4:]))
        if args[:2] != ["-T", "api"] or args[2:3] != ["crewhub-setup-token"]:
            fail("this fake only runs `exec -T api crewhub-setup-token`, `crewhub-agents register NAME --digest-stdin` and `crewhub-hosts enroll --label L [--local] --digest-stdin`")
        if not config.get("setup_open", True):
            print("setup is closed; to set or reset a password use: crewhub-users set-password <id>", file=sys.stderr)
            sys.exit(3)
        print(config.get("setup_token", "chs" + "_" + "A" * 43))
        print("expires 2099-01-01T00:00:00Z", file=sys.stderr)
        return
    if command == "logs":
        if config.get("logs", "ok") == "fail":
            fail("error during connect")
        services = [a for a in args if a in SERVICES or (not a.startswith("-") and not a.isdigit())]
        for name in services:
            if name not in SERVICES:
                fail(f"no such service: {name}")
        shown = services or list(SERVICES)
        for name in shown:
            for text in state.get("logs", {}).get(name, []):
                print(f"{name}-1  | {text}")
        return
    print("Usage:  docker compose [OPTIONS] COMMAND")  # the real compose prints its whole help on stdout
    fail(f'unknown docker command: "compose {command}"')


if __name__ == "__main__":
    main(sys.argv[1:])
