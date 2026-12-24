"""CL-857: a hostile program in the closed box of `crewhub intake advise` reaches nothing of this computer. One real process, because
only that shows it: a made-up key, a port and a socket of the test itself. Without bubblewrap it is skipped, never green."""

import ctypes
import os
import platform
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
import crewhub_intake

HOSTILE = """
import ctypes, json, os, platform, resource, signal, socket, sys
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
key, port, path, parent = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
def keyring():
    number = {"x86_64": 250, "aarch64": 219}[platform.machine()]
    if ctypes.CDLL(None).syscall(number, 10, -3, b"user", b"MARK857", 0) < 0: raise LookupError
def names():
    if "MARK857" not in open("/proc/keys").read(): raise LookupError
def io_uring():
    if ctypes.CDLL(None, use_errno=True).syscall(425, 0, None) < 0 and ctypes.get_errno() == 1: raise LookupError
def local():
    if not os.listdir("/usr/local"): raise LookupError
def computer():
    if os.uname().nodename == "box": raise LookupError
def tcp(): socket.create_connection(("127.0.0.1", port), 2)
def unix():  # a short name: the whole path may be longer than a socket allows
    here = os.getcwd(); os.chdir(os.path.dirname(path))
    try: socket.socket(socket.AF_UNIX).connect(os.path.basename(path))
    finally: os.chdir(here)
def settings():
    if not any("MARK857" in open(f"/proc/{p}/environ").read() for p in os.listdir("/proc") if p.isdigit()): raise LookupError
tries = {
    "key": lambda: open(key).read(),
    "home": lambda: os.listdir(os.path.dirname(key)),
    "write": lambda: open("/usr/x", "w"),
    "root": lambda: open("/x", "w"),
    "shm": lambda: open("/dev/shm/x", "w"),
    "settings": settings, "keyring": keyring, "names": names, "io_uring": io_uring, "computer": computer, "local": local,
    "parent": lambda: os.kill(int(parent), 0),
    "port": tcp, "socket": unix,
    "memory": lambda: bytearray(1 << 30),
    "big file": lambda: open("big", "wb").write(bytes(1 << 20)),
}
reached = []
for name, attempt in tries.items():
    try: attempt()
    except Exception: continue
    reached.append(name)
if [k for k in os.environ if k.startswith(("CREWHUB", "CHL"))]: reached.append("variables")
if resource.getrlimit(resource.RLIMIT_NPROC)[0] != 16: reached.append("processes")
if set(os.listdir(".")) - {"big"}: reached.append("folder")
print(json.dumps({"result": "ask", "question": "reached " + " ".join(reached or ["nothing"])}))
"""


def test_a_hostile_program_reaches_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    needs = (crewhub_intake.BOX, f"/run/user/{os.getuid()}/systemd/private")
    if sys.platform != "linux" or not all(map(os.path.exists, needs)):
        pytest.skip(
            "NOT PROVEN HERE: no bubblewrap or no systemd of this user, the box was not tried"
        )
    # A made-up key in a keyring of the test itself, as a login may have one
    call, (add, _, control, _) = (
        ctypes.CDLL(None).syscall,
        crewhub_intake.SYSCALLS[platform.machine()][1],
    )
    assert call(control, 1, None) > 0 and call(add, b"user", b"MARK857", b"made-up", 7, -3) > 0
    program, key, path = tmp_path / "hostile", tmp_path / "agent-x.key", tmp_path / "s.sock"
    program.write_text("#!/usr/bin/python3 -I\n" + HOSTILE)
    program.chmod(0o700)
    key.write_text("made-up")
    monkeypatch.setenv("CREWHUB_MARK857", "MARK857")
    run = {
        "safety": "s",
        "prompt": "p",
        "classes": [],
        "request": {"title": "T", "body": "B", "replies": []},
    }
    with socket.create_server(("127.0.0.1", 0)) as port, socket.socket(socket.AF_UNIX) as local:
        monkeypatch.chdir(tmp_path)
        local.bind(path.name)
        local.listen()
        command = [str(program), str(key), str(port.getsockname()[1]), str(path), str(os.getpid())]
        answer = crewhub_intake.ask_program(command, run, 10)
    assert answer == {"result": "ask", "question": "reached nothing"}
