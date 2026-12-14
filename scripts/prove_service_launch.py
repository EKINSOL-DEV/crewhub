#!/usr/bin/env python3
"""Proof of the service launcher, the venv and the ports on LINUX (CL-536 slice 3, plan proof item 11 and the launcher's contract).

    scripts/prove-service-launch.sh [<short scratch base dir>]

Run directly or through your own job wrapper. Requires uv, network access for `uv sync` and free ports 8420 and 8421.

Everything happens in ONE new scratch folder `<base>/clp.XXXXXXXX` (base default /tmp: a unix socket path is limited to ~100 characters and the service
puts its socket under $HOME, so the base must be SHORT) with a throwaway HOME: XD/XC/XS of a fake install, staged releases of this very commit (two carry
extra migrations so a migration is pending), the real launcher, the real server in the real venv. uv and every staging call run with that HOME and with
their cache, data and python folders INSIDE the scratch folder. It never touches 8091/9443, the live socket, the live database or the real HOME. A fake
`tailscale` in the scratch folder answers the Serve questions (the real one would read this machine's real mapping). Outside the scratch folder it writes
NOTHING; the network is used for packages and for the Python uv provisions. The ports are checked FIRST; a busy 8420/8421 stops the run (exit 3).
Everything it started is stopped in `finally`, by the process group it made (never by name). The scratch folder is left in place (the releases in it are
read-only: `chmod -R u+w` it first). Exit 0 only when every check passed.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "clients"))
import crewhub_launch as launch  # noqa: E402
import service_backup  # noqa: E402
import service_ports  # noqa: E402
import service_release  # noqa: E402

PORT = service_ports.DEFAULT_MAIN
INSTALL = "0123456789abcdef0123"
LAUNCHER_FILES = ("crewhub_launch.py", "service_ports.py", "service_release.py", "service_backup.py", "service_jobs.py")  # the launcher and every sibling it imports
failures: list[str] = []
started: list[subprocess.Popen[bytes]] = []


def check(ok: bool, what: str) -> None:
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        failures.append(what)


def schema(xs: Path) -> int:
    conn = sqlite3.connect(f"{(xs / 'state' / 'crewhub.db').as_uri()}?mode=ro", uri=True)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def health() -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=3) as r:
            return json.loads(r.read())
    except Exception:  # noqa: BLE001
        return None


def listening() -> bool:
    s = socket.socket()
    s.settimeout(1)
    try:
        return s.connect_ex(("127.0.0.1", PORT)) == 0
    finally:
        s.close()


def thaw(path: Path) -> None:
    """Give the owner write access back to a copy of a read-only release (a test needs to change it)."""
    for here, dirs, files in os.walk(path, followlinks=False):
        for name in dirs + files:
            item = Path(here) / name
            if not item.is_symlink():
                os.chmod(item, os.lstat(item).st_mode | 0o200)
    os.chmod(path, os.lstat(path).st_mode | 0o200)


def stage(xd: Path, tag: str, extra_migrations: list[str], uv: str, uv_env: dict[str, str]) -> Path:
    release = xd / "releases" / tag
    release.mkdir(parents=True)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    archive = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(release, filter="data")  # noqa: S202 - our own git archive
    (release / "RELEASE").write_text(f"version={tag}\ncommit={commit}\ndate=2026-10-25T00:00:00+00:00\n")
    (release / "WEB-BUILT").write_text("built-web=apps/web/dist\n")
    (release / "apps/web/dist").mkdir(parents=True, exist_ok=True)
    (release / "apps/web/dist/index.html").write_text("<!doctype html><title>proof</title>\n")  # the web is slice 2's proof, not this one's
    folder = release.joinpath(*launch.MIGRATIONS)
    n = len([p for p in folder.iterdir() if launch.MIGRATION_RE.fullmatch(p.name)])
    for name in extra_migrations:  # the same names in a later release are the same migrations (b is a prefix of c)
        n += 1
        (folder / f"{n:03d}_{name}.sql").write_text(f"CREATE TABLE {name} (x INTEGER);\n")
    service_release.build_venv(release, uv=uv, env=uv_env)
    service_release.record_tree_hash(release)
    service_release.freeze(release)
    return release


def copy_launcher(bin_dir: Path) -> None:
    """The launcher (as `crewhub-launch`) and its siblings, into the service's bin folder."""
    for name in LAUNCHER_FILES:
        shutil.copy2(ROOT / "clients" / name, bin_dir / ("crewhub-launch" if name == "crewhub_launch.py" else name))


def point(xd: Path, tag: str) -> None:
    tmp = xd / "current.tmp"
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(f"releases/{tag}", tmp)
    os.replace(tmp, xd / "current")


def set_manifest(xc: Path, **fields: object) -> None:
    data = {"v": 1, "install_id": INSTALL, "port": PORT}
    data.update(fields)
    path = xc / "service.json"
    path.write_text(json.dumps(data))
    path.chmod(0o600)


def group_alive(pgid: int) -> bool:
    """Is any process left in the process group `pgid` (a zombie counts until its parent reaps it)?"""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def kill_group(proc: subprocess.Popen[bytes] | subprocess.Popen[str]) -> int | None:
    """Stop EVERYTHING the launcher started: its process group (it was started with start_new_session, so the group id is its pid), by that
    id, never by name: SIGTERM, then SIGKILL, and wait until no member is left, also when the leader has already exited."""
    pgid = proc.pid
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not group_alive(pgid):
            break
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            break
        deadline = time.time() + 10
        while group_alive(pgid) and time.time() < deadline:
            proc.poll()  # reap the leader so it is not a zombie holding the group
            time.sleep(0.1)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    return proc.returncode


def run_group(cmd: list[str], env: dict, args: list[str] | None = None, wait_s: float = 300, pass_fds: tuple[int, ...] = ()) -> subprocess.CompletedProcess[str]:
    """Run the launcher to the end in its own process group; on a timeout the whole group is stopped before the error is raised."""
    proc = subprocess.Popen([*cmd, *(args or [])], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, start_new_session=True, pass_fds=pass_fds)
    started.append(proc)
    try:
        out, err = proc.communicate(timeout=wait_s)
    except subprocess.TimeoutExpired:
        kill_group(proc)
        raise
    if group_alive(proc.pid):
        kill_group(proc)  # a member that outlived the leader
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def run_launcher(bin_: Path, env: dict, args: list[str] | None = None, wait_s: float = 120) -> subprocess.CompletedProcess[str]:
    return run_group([str(bin_)], env, args, wait_s)


def start(bin_: Path, env: dict, logs: Path, name: str) -> subprocess.Popen[bytes]:
    out, err = open(logs / f"{name}.out", "wb"), open(logs / f"{name}.err", "wb")
    proc = subprocess.Popen([str(bin_)], env=env, stdout=out, stderr=err, stdin=subprocess.DEVNULL, start_new_session=True)
    started.append(proc)
    return proc


def wait_health(proc: subprocess.Popen[bytes], rid: str, seconds: float = 90) -> dict | None:
    end = time.time() + seconds
    while time.time() < end and proc.poll() is None:
        body = health()
        if body and body.get("releaseId") == rid:
            return body
        time.sleep(0.5)
    return None


def stop(proc: subprocess.Popen[bytes]) -> int:
    """SIGTERM to the launcher (our own child); it forwards it and exits with the server's outcome; then nothing of its group may be left."""
    proc.terminate()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        kill_group(proc)
    if group_alive(proc.pid):
        kill_group(proc)
    return proc.returncode


def main() -> int:
    uv = shutil.which("uv")
    if uv is None:
        print("prove-service-launch: uv is needed", file=sys.stderr)
        return 3
    problems = service_ports.ports_ok(PORT, bind="both", serve_ports=lambda: set())  # no real `tailscale` call here
    if problems:
        print("prove-service-launch: STOP, the proof's ports are not free:", *problems, sep="\n  ", file=sys.stderr)
        return 3
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp")  # noqa: S108 - SHORT on purpose (unix socket path limit)
    scratch = Path(tempfile.mkdtemp(prefix="clp.", dir=base))
    try:
        return prove(scratch, uv)
    finally:
        for proc in started:  # also a leader that already exited may have left members
            if group_alive(proc.pid):
                kill_group(proc)


def prove(scratch: Path, uv: str) -> int:
    home = scratch / "home"
    xd, xc, xs = (home / ".local/share/crewhub-loops", home / ".config/crewhub-loops", home / ".local/state/crewhub-loops")
    logs, fakebin = scratch / "logs", scratch / "fakebin"
    for folder in (home, xd / "bin", xd / "releases", xc / "secrets", xs / "state", logs, fakebin, scratch / "xdg-cache", scratch / "xdg-data"):
        folder.mkdir(parents=True, exist_ok=True)
    for folder in (home, xd, xd / "releases", xc, xc / "secrets", xs, xs / "state"):
        folder.chmod(0o700)
    print(f"scratch folder: {scratch} (left in place; chmod -R u+w it before removing)")
    fake = fakebin / "tailscale"
    fake.write_text('#!/bin/sh\nif [ -f "$CLP_SERVE_FAIL" ]; then exit 1; fi\ncat "$CLP_SERVE_JSON"\n')
    fake.chmod(0o755)
    serve_json = scratch / "serve.json"
    serve_json.write_text("{}")
    env = {
        "HOME": str(home), "PATH": f"{fakebin}:{os.environ['PATH']}", "LANG": "C.UTF-8",
        "CLP_SERVE_JSON": str(serve_json), "CLP_SERVE_FAIL": str(scratch / "serve.fail"),
    }  # fmt: skip
    uv_env = {
        "HOME": str(home), "UV_CACHE_DIR": str(scratch / "uv-cache"), "XDG_CACHE_HOME": str(scratch / "xdg-cache"),
        "XDG_DATA_HOME": str(scratch / "xdg-data"), "UV_PYTHON_INSTALL_DIR": str(scratch / "uv-python"),
    }  # fmt: skip

    print("== 1. ports (proof item 11)")
    none = {"serve_ports": lambda: set(), "port_in_use": lambda p: False}
    for bad in (8089, 8090, 9442, 8091, 8098, 9443, 80, 65535):
        check(bool(service_ports.ports_ok(bad, bind="none", **none)), f"--port {bad} is refused")
    check(service_ports.ports_ok(PORT, bind="none", **none) == [], "8420/8421 pass the policy")
    sample = json.dumps({"TCP": {"9443": {"HTTPS": True}}, "Web": {"host.ts.net:9443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8421"}}}}})
    saved = service_ports.shutil.which
    service_ports.shutil.which = lambda _name: "/fake/tailscale"  # type: ignore[assignment]
    try:
        mapped = service_ports.serve_mapping_ports(lambda *a, **k: subprocess.CompletedProcess(a, 0, sample, ""))
        check(mapped == {9443, 8421}, "a Serve mapping's listen port and its proxy target are both read")
        try:
            service_ports.serve_mapping_ports(lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "stopped"))
            check(False, "an unreadable Serve mapping is a refusal")
        except service_ports.ServeUnreadable:
            check(True, "an installed Tailscale whose Serve mapping cannot be read is a refusal (fail closed)")
    finally:
        service_ports.shutil.which = saved
    check(bool(service_ports.ports_ok(PORT, bind="none", serve_ports=lambda: {8421}, port_in_use=lambda p: False)), "a Serve mapping on main+1 is refused at install")
    check(service_ports.ports_ok(PORT, bind="none", serve_ports=lambda: {8421}, port_in_use=lambda p: False, allow_sharing_target=True) == [], "...and allowed at start (the owner's own sharing)")
    check(bool(service_ports.ports_ok(PORT, bind="none", serve_ports=lambda: {8420}, port_in_use=lambda p: False, allow_sharing_target=True)), "a Serve mapping on the main port is refused even at start")
    wild = socket.socket()
    wild.bind(("0.0.0.0", PORT + 1))  # noqa: S104 - a test listener
    wild.listen(1)
    check(service_ports.in_use(PORT + 1), "a WILDCARD listener on the sharing port is seen")
    wild.close()
    if socket.has_ipv6:
        six = socket.socket(socket.AF_INET6)
        six.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        six.bind(("::1", PORT + 1))
        six.listen(1)
        check(service_ports.in_use(PORT + 1), "an IPv6-ONLY listener on the sharing port is seen")
        six.close()
    check(not service_ports.in_use(PORT) and not service_ports.in_use(PORT + 1), "...and a free port is free (no TIME_WAIT false alarm)")
    mac_ok = "Active Internet connections (including servers)\nProto Recv-Q Send-Q  Local Address          Foreign Address        (state)\ntcp4       0      0  *.8420                 *.*                    LISTEN\ntcp6       0      0  ::1.8421               *.*                    LISTEN\ntcp4       0      0  127.0.0.1.51234        127.0.0.1.80           ESTABLISHED\n"
    saved_which = service_ports.shutil.which
    service_ports.shutil.which = lambda _name: "/fake/netstat"  # type: ignore[assignment]
    try:
        seen = service_ports._listening_from_netstat(lambda *a, **k: subprocess.CompletedProcess(a, 0, mac_ok, ""))
        check(seen == {8420, 8421}, "macOS netstat output: the listening ports are read (wildcard and IPv6 forms)")
        header = "Active Internet connections (including servers)\nProto Recv-Q Send-Q  Local Address          Foreign Address        (state)\n"
        for label, out, rc in (("garbage output", "nothing useful here\n", 0), ("a failing netstat", "", 1), ("rows without the Proto header", "tcp4 0 0 *.8420 *.* LISTEN\n", 0), ("a row it cannot parse", header + "tcp4 0 0 LISTEN\n", 0)):
            try:
                service_ports._listening_from_netstat(lambda *a, _o=out, _r=rc, **k: subprocess.CompletedProcess(a, _r, _o, ""))
                check(False, f"netstat: {label} is a refusal")
            except service_ports.ListenUnreadable:
                check(True, f"netstat: {label} is a refusal (fail closed)")
    finally:
        service_ports.shutil.which = saved_which
    import builtins

    real_open = builtins.open
    for label, content in (("an empty file", ""), ("rows without the header", "0: 0100007F:1F90 00000000:0000 0A x\n"), ("a row it cannot parse", "  sl  local_address rem_address   st tx\n garbage\n")):
        builtins.open = lambda name, *a, _c=content, **k: io.StringIO(_c) if name == "/proc/net/tcp" else real_open(name, *a, **k)  # type: ignore[assignment]
        try:
            service_ports._listening_from_proc()
            check(False, f"/proc/net/tcp: {label} is a refusal")
        except service_ports.ListenUnreadable:
            check(True, f"/proc/net/tcp: {label} is a refusal (fail closed)")
        finally:
            builtins.open = real_open
    check(bool(service_ports._listening_from_proc()), "the real /proc/net/tcp and tcp6 headers are understood and list listeners")
    unreadable = service_ports.ports_ok(PORT, bind="both", serve_ports=lambda: set(), port_in_use=lambda p: (_ for _ in ()).throw(service_ports.ListenUnreadable("x")))
    check(unreadable == ["x"], "ports_ok turns an unreadable socket list into a refusal")
    check(bool(service_ports.ports_ok(PORT, bind="sharing", serve_ports=lambda: set(), port_in_use=lambda p: p == PORT + 1)), "bind=sharing judges the sharing port")
    check(service_ports.ports_ok(PORT, bind="sharing", serve_ports=lambda: set(), port_in_use=lambda p: p == PORT) == [], "...and never the main port (the API's own)")

    print("== 2. stage releases (two uv sync --locked calls each, the build backend from the lock; all inside the scratch folder)")
    stage(xd, "v0.0.1-s3a", [], uv, uv_env)
    release_a = xd / "releases/v0.0.1-s3a"
    check((release_a / ".venv-ok").is_file() and service_release.is_frozen(release_a), "release A: venv made, .venv-ok written, folder read-only")
    note = json.loads((release_a / ".venv-ok").read_text())
    check(sorted(note) == ["python", "release_id", "tree_sha256", "uv_lock_sha256", "venv_sha256"], "the venv note holds the lock, the release id, the tree hash and the venv hash")
    broken = xd / "releases" / "v0.0.1-s3x"
    shutil.copytree(release_a, broken, ignore=shutil.ignore_patterns(".venv"), symlinks=True)
    thaw(broken)
    (broken / "RELEASE").write_text((broken / "RELEASE").read_text().replace("s3a", "s3x"))
    pyproject = broken / "services/api/pyproject.toml"
    text = pyproject.read_text()
    assert '"python-multipart>=0.0.9",' in text
    pyproject.write_text(text.replace('"python-multipart>=0.0.9",', '"python-multipart>=0.0.9",\n  "a-package-the-lock-does-not-know>=1",', 1))
    try:
        service_release.build_venv(broken, uv=uv, env=uv_env)
        check(False, "an out-of-date lock is refused")
    except service_release.ReleaseRefused as exc:
        check("uv sync --locked failed" in str(exc), "an out-of-date lock is refused by uv sync --locked")
    stage(xd, "v0.0.1-s3b", ["s3_proof_b"], uv, uv_env)
    stage(xd, "v0.0.1-s3c", ["s3_proof_b", "s3_proof_c"], uv, uv_env)
    commit = (release_a / "RELEASE").read_text().split("commit=")[1].split()[0]
    rid = {k: f"v0.0.1-s3{k}+{commit}" for k in "abc"}

    print("== 3. install the fake service (manifest, plugin key, the launcher and its siblings in XD/bin)")
    set_manifest(xc, release=rid["a"])
    key = xc / "secrets/plugin-secrets.key"
    key.write_bytes(os.urandom(32))
    key.chmod(0o400)
    bin_ = xd / "bin" / "crewhub-launch"
    copy_launcher(xd / "bin")
    bin_.chmod(0o755)
    point(xd, "v0.0.1-s3a")

    print("== 4. ordinary start, a second owner, the refusals")
    serve_json.write_text(json.dumps({"Web": {"me.ts.net:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{PORT + 1}"}}}}}))  # the owner's own sharing
    proc = start(bin_, env, logs, "a")
    body = wait_health(proc, rid["a"])
    check(body is not None and body.get("installId") == INSTALL, "the service answers /api/health with its release id and install id (a Serve mapping to the sharing port is allowed)")
    check((xs / "state/.owner-lock-v1").is_file() and (xs / "state/.owner.lock").is_file(), "the lock file and (the server's) marker are in the state folder")
    second = run_launcher(bin_, env)
    check(second.returncode == 6 and "another owner holds the database" in second.stderr, "a second launcher is refused, naming the owner")
    check(run_launcher(bin_, env, ["--candidate", rid["a"], "--migrate-only"]).returncode == 6, "the candidate mode without an update in progress is refused")
    check(run_launcher(bin_, env, ["--bogus"]).returncode == 2, "an argument in ordinary mode is a usage error (exit 2)")
    check(run_launcher(bin_, env, ["--candidate"]).returncode == 2, "a bare --candidate is a usage error (exit 2)")
    (xs / "update").mkdir(mode=0o700, exist_ok=True)
    (xs / "update/IN-PROGRESS").write_text("proof\n")
    refused = run_launcher(bin_, env)
    check(refused.returncode == 6 and "update is in progress" in refused.stderr, "IN-PROGRESS: the launcher refuses before anything else")
    os.unlink(xs / "update/IN-PROGRESS")
    code = stop(proc)
    check(code == 0, f"stopped with SIGTERM (exit {code})")
    check(not listening(), "the main port is closed after the stop")
    text = (logs / "a.out").read_text(errors="replace") + (logs / "a.err").read_text(errors="replace")
    check(str(home) not in text, "no home path in the launcher's stdout/stderr (the scrubber)")
    check(schema(xs) >= 100, f"the fresh database was migrated to schema {schema(xs)}")
    proc = start(bin_, env, logs, "a2")
    check(wait_health(proc, rid["a"]) is not None, "a restart right after a stop works (no TIME_WAIT refusal of the ports guard)")
    stop(proc)
    leader = subprocess.Popen(["sh", "-c", "sleep 600 & exit 0"], start_new_session=True)  # a leader that exits and leaves a member behind
    leader.wait()
    started.append(leader)
    time.sleep(0.3)
    check(group_alive(leader.pid), "the cleanup helper's own test: a member outlives its group leader")
    kill_group(leader)
    check(not group_alive(leader.pid), "...and the group is stopped by its id until no member is left")

    print("== 5. refusals of the start: ports guard, adoption, the release's proof, the manifest")
    serve_json.write_text(json.dumps({"TCP": {"8420": {"TCPForward": f"127.0.0.1:{PORT}"}}}))
    check(run_launcher(bin_, env).returncode == 6, "a Serve mapping on the MAIN port: the start is refused (the full guard, not only the policy)")
    (scratch / "serve.fail").write_text("x")
    unreadable = run_launcher(bin_, env)
    check(unreadable.returncode == 6 and "serve status" in unreadable.stderr, "an installed Tailscale whose mapping cannot be read: the start is refused")
    os.unlink(scratch / "serve.fail")
    serve_json.write_text("{}")
    hold = socket.socket(socket.AF_INET6)
    hold.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    hold.bind(("::1", PORT + 1))
    hold.listen(1)
    check(run_launcher(bin_, env).returncode == 6, "an IPv6-only listener on the sharing port: the start is refused")
    hold.close()
    os.unlink(xs / "state/.owner-lock-v1")
    adopt = run_launcher(bin_, env)
    check(adopt.returncode == 6 and "crewhub migrate --adopt" in adopt.stderr, "an existing database without the marker is refused (run crewhub migrate --adopt once as the owner)")
    check(not (xs / "state/.owner-lock-v1").exists(), "...and the launcher did not write the marker")
    (xs / "state/.owner-lock-v1").write_text("1\n")  # what the installer or the adopt command does
    unfrozen = xd / "releases" / "v0.0.1-s3u"
    shutil.copytree(release_a, unfrozen, symlinks=True)
    thaw(unfrozen)
    (unfrozen / "RELEASE").write_text((unfrozen / "RELEASE").read_text().replace("s3a", "s3u"))
    set_manifest(xc, release=f"v0.0.1-s3u+{commit}")
    point(xd, "v0.0.1-s3u")
    check(run_launcher(bin_, env).returncode == 6, "a release folder that is writable (not frozen) is refused")
    service_release.freeze(unfrozen)
    other = run_launcher(bin_, env)
    check(other.returncode == 6 and "another release" in other.stderr, "a venv made for another release (a copy under a new name) is refused")
    thaw(unfrozen)
    note_path = unfrozen / ".venv-ok"
    note_path.write_text(note_path.read_text().replace("s3a", "s3u"))  # now the note says it is for THIS folder ...
    (unfrozen / "README.md").write_text("changed\n")  # ... but a file changed after the venv was made
    service_release.freeze(unfrozen)
    changed = run_launcher(bin_, env)
    check(changed.returncode == 6 and "not what its environment was made for" in changed.stderr, "a release whose files changed after the venv was made is refused")
    lockd = xd / "releases" / "v0.0.1-s3y"
    shutil.copytree(release_a, lockd, ignore=shutil.ignore_patterns(".venv"), symlinks=True)
    thaw(lockd)
    (lockd / "RELEASE").write_text((lockd / "RELEASE").read_text().replace("s3a", "s3y"))
    with open(lockd / "services/api/uv.lock", "a") as handle:
        handle.write("\n# changed after the venv was made\n")
    service_release.freeze(lockd)
    set_manifest(xc, release=f"v0.0.1-s3y+{commit}")
    point(xd, "v0.0.1-s3y")
    check("uv.lock" in run_launcher(bin_, env).stderr, "a release whose uv.lock is not the one its venv was made for is refused")
    set_manifest(xc, release=rid["b"])
    point(xd, "v0.0.1-s3a")
    wrong = run_launcher(bin_, env)
    check(wrong.returncode == 6 and "another release than the manifest" in wrong.stderr, "a pointer to a release the manifest does not expect is refused")
    set_manifest(xc, release=rid["a"], port=8089)
    check(run_launcher(bin_, env).returncode == 6, "a manifest with port 8089 (sharing 8090) is refused at start")
    set_manifest(xc, release=rid["a"])

    print("== 6. the backup gate: pending migration, backup fails -> no start; backup works -> archive, proof consumed, migrated")
    before = schema(xs)
    set_manifest(xc, release=rid["b"])
    point(xd, "v0.0.1-s3b")
    (xs / "backup").mkdir(mode=0o700, exist_ok=True)
    (xs / "backup").chmod(0o500)
    failed = run_launcher(bin_, env)
    (xs / "backup").chmod(0o700)
    check(failed.returncode == 6 and "no verified backup" in failed.stderr, "backup folder unwritable: the launcher refuses, no migration")
    check(schema(xs) == before and not listening(), "...the schema is unchanged and nothing listens")
    proc = start(bin_, env, logs, "b")
    check(wait_health(proc, rid["b"]) is not None, "with a working backup the new release starts")
    archives = sorted(p for p in (xs / "backup").iterdir() if p.name.startswith("crewhub-backup-"))
    check(len(archives) == 1 and schema(xs) == before + 1, f"one archive was made and the schema went {before} -> {schema(xs)}")
    if archives:
        with tarfile.open(archives[0]) as tar:
            meta = json.loads(tar.extractfile("BACKUP.json").read())  # type: ignore[union-attr]
            check(sorted(tar.getnames()) == ["BACKUP.json", "crewhub.db", "uploads.tar"] and meta["user_version"] == before, "the archive holds the three parts and the schema before the migration")
    check(not [p for p in (xs / "backup").iterdir() if p.name.startswith(".gate-")], "the one-run proof was consumed")
    code = stop(proc)
    check(code == 0, f"stopped (exit {code})")

    print("== 7. the candidate mode (the updater's migrate step): refusals, then the real thing; it never listens")
    rid_c, release_c = rid["c"], xd / "releases/v0.0.1-s3c"
    lock_fd = launch.take_lock(xs / "state", INSTALL, "updater")  # the driver plays the updater and holds the lock
    cenv = dict(env, CHL_OWNER_LOCK_FD=str(lock_fd))
    set_manifest(xc, release=rid["b"], next=rid_c)

    def candidate(extra_env: dict | None = None, fds: tuple[int, ...] = ()) -> subprocess.CompletedProcess[str]:
        return run_group([str(bin_)], dict(cenv, **(extra_env or {})), ["--candidate", rid_c, "--migrate-only"], 300, fds)

    def write_update(phase: str = "migrating", mode: int = 0o600, **over: object) -> None:
        update = xs / "update"
        update.mkdir(mode=0o700, exist_ok=True)
        (update / "IN-PROGRESS").write_text("jid1\n")
        token = {"v": 1, "journal_id": "jid1", "updater_pid": os.getpid(), "release_id": rid_c, "tree_sha256": service_release.recorded_tree_hash(release_c), "proof": proof.name}
        token.update(over)
        (update / "candidate-token").write_text(json.dumps(token))
        (update / "candidate-token").chmod(mode)
        (update / "journal").write_text(json.dumps({"id": "jid1", "phase": phase}) + "\n")

    archive, have = service_backup.make_archive(xs, version="v0.0.1-s3c", commit=commit, install_id=INSTALL)
    proof = service_backup.write_proof(archive, have)
    check(candidate(fds=(lock_fd,)).returncode == 6, "no update in progress: refused")
    write_update(phase="stopping")
    check(candidate(fds=(lock_fd,)).returncode == 6, "a phase other than migrating: refused")
    write_update(release_id="v0.0.1-s3c+" + "0" * 40)
    check(candidate(fds=(lock_fd,)).returncode == 6, "a token for another release id: refused")
    write_update(updater_pid=os.getpid() + 1)
    check(candidate(fds=(lock_fd,)).returncode == 6, "a token naming another updater pid: refused")
    write_update(tree_sha256="0" * 64)
    check(candidate(fds=(lock_fd,)).returncode == 6, "a wrong tree hash in the token: refused")
    write_update(mode=0o644)
    mode_run = candidate(fds=(lock_fd,))
    check(mode_run.returncode == 6 and "private" in mode_run.stderr, "a token that others can read (0644): refused")
    write_update()
    check(candidate(extra_env={"CHL_OWNER_LOCK_FD": ""}).returncode == 6, "no inherited lock descriptor: refused")
    write_update()
    plain = os.open(xs / "state/.owner.lock", os.O_RDWR)
    os.set_inheritable(plain, True)
    check(candidate(extra_env={"CHL_OWNER_LOCK_FD": str(plain)}, fds=(plain,)).returncode == 6, "a second open of the lock file that holds nothing: refused")
    os.close(plain)
    set_manifest(xc, release=rid["b"], next=rid["b"])
    write_update()
    check(candidate(fds=(lock_fd,)).returncode == 6, "a manifest that does not name this release as `next`: refused")
    set_manifest(xc, release=rid["b"], next=rid_c)
    thaw(release_c)
    (release_c / "README.md").write_text((release_c / "README.md").read_text() + "\nchanged after staging\n")
    service_release.freeze(release_c)
    write_update()
    check(candidate(fds=(lock_fd,)).returncode == 6, "a release folder changed after staging: refused")
    thaw(release_c)
    shutil.copy2(ROOT / "README.md", release_c / "README.md")
    service_release.freeze(release_c)
    versions_before = schema(xs)
    write_update()
    done = candidate(fds=(lock_fd,))
    check(done.returncode == 0 and schema(xs) == versions_before + 1, f"the candidate migrated {versions_before} -> {schema(xs)} and exited (exit {done.returncode})")
    check(not listening(), "...and never listened on the main port")
    check(str(home) not in done.stdout + done.stderr, "...and its output went through the scrubber")
    again = candidate(fds=(lock_fd,))
    check(again.returncode == 6, "a second candidate with the same token is refused (single use)")
    check(not (xs / "update/candidate-token").exists(), "...the token is gone")
    for name in ("IN-PROGRESS", "journal"):
        os.unlink(xs / "update" / name)
    os.close(lock_fd)
    set_manifest(xc, release=rid_c)
    point(xd, "v0.0.1-s3c")
    proc = start(bin_, env, logs, "c")
    check(wait_health(proc, rid_c) is not None, "after the pointer moved, the ordinary start runs the new release (nothing pending, no backup)")
    stop(proc)

    print("== proof:", "OK" if not failures else f"FAILED ({len(failures)})")
    for item in failures:
        print("  failed:", item)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
