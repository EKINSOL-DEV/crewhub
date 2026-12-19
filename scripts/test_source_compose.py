"""The Compose proof (scripts/prove_compose.py): a rendered configuration that would act on another project, on shared resources
or outside the proof's temporary folder is refused before anything is built; and a whole run, against a fake `subprocess.run`
(no docker, no git), keeps every Compose call on its own project with a filtered environment, refuses what a project of its
name left behind, always takes the project down once started, and removes its temporary folder only after PROOF PASSED.

Run with: python3 -m unittest discover -s scripts -p test_source_compose.py
"""

import contextlib
import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("prove_compose", Path(__file__).resolve().parent / "prove_compose.py")
prove = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = prove
SPEC.loader.exec_module(prove)

FOLDER = os.path.realpath("/tmp") + "/crewhub-prove-compose.abc123"  # as the proof resolves its folder (macOS: /private/tmp)
PORT = 18791
PROJECT = "crewhub-prove-compose-0a1b2c3d"


def rendered() -> dict:
    """What `docker compose config --format json` gives for the two files, in the parts the check reads."""
    bind = lambda sub, target: {"type": "bind", "source": f"{FOLDER}/state-home/{sub}", "target": target}  # noqa: E731
    return {
        "name": PROJECT,
        "services": {
            "api": {
                "build": {"context": f"{FOLDER}/clone", "dockerfile": "infra/api.Dockerfile"},
                "volumes": [bind("state", "/state"), bind("uploads", "/data/uploads"), bind("run", "/run/crewhub-loops")],
            },
            "web": {
                "build": {"context": f"{FOLDER}/clone", "dockerfile": "infra/web.Dockerfile"},
                "ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 8080, "published": str(PORT), "protocol": "tcp"}],
            },
        },
        "networks": {"default": {"name": f"{PROJECT}_default"}},
        "volumes": {"chl-state": {"name": f"{PROJECT}_chl-state"}, "chl-uploads": {"name": f"{PROJECT}_chl-uploads"}},
    }


def second_port(c):
    c["services"]["web"]["ports"].append({"host_ip": "127.0.0.1", "target": 8080, "published": "8091"})


def port_without_host_ip(c):
    del c["services"]["web"]["ports"][0]["host_ip"]


def bind_outside(c):
    c["services"]["api"]["volumes"][0]["source"] = "/home/someone/.local/state/crewhub/state"


# One independent change per refusal, each with the words of its own reason.
MUTATIONS = {
    "the project name alone": (lambda c: c.update(name="crewhub-loops"), "not 'crewhub-prove-compose-0a1b2c3d'"),
    "a second port": (second_port, "not only 127.0.0.1:18791"),
    "a port without host_ip": (port_without_host_ip, "not only 127.0.0.1:18791"),
    "a bind outside the folder": (bind_outside, "outside the temporary folder"),
    "an explicit image": (lambda c: c["services"]["web"].update(image="crewhub-loops-web"), "names its own image"),
    "build tags": (lambda c: c["services"]["web"]["build"].update(tags=["crewhub-loops-web"]), "adds build tags"),
    "a container name": (lambda c: c["services"]["api"].update(container_name="api"), "names its own container"),
    "an external network": (lambda c: c["networks"]["default"].update(external=True), "network default is external"),
    "a volume named outside the project": (
        lambda c: c["volumes"]["chl-state"].update(name="shared-state"),
        "volume chl-state is named 'shared-state', outside the project",
    ),
    "volume driver_opts": (
        lambda c: c["volumes"]["chl-state"].update(driver_opts={"type": "none", "o": "bind", "device": "/srv"}),
        "sets a driver or driver_opts",
    ),
}


class ConfigCheckTests(unittest.TestCase):
    def test_each_unsafe_configuration_is_refused_with_its_reason(self):
        self.assertEqual(prove.judge_config(rendered(), PROJECT, PORT, FOLDER), [])
        for name, (mutate, reason) in MUTATIONS.items():
            with self.subTest(name):
                config = copy.deepcopy(rendered())
                mutate(config)
                problems = prove.judge_config(config, PROJECT, PORT, FOLDER)
                self.assertTrue(any(reason in p for p in problems), problems)

    def test_a_temporary_folder_the_api_refuses_as_a_home_is_refused(self):
        self.assertEqual(prove.refused_home_root("/var/tmp/crewhub-prove-compose.x"), "var")
        self.assertEqual(prove.refused_home_root("/run/user/1000/crewhub-prove-compose.x"), "run")
        self.assertIsNone(prove.refused_home_root("/tmp/crewhub-prove-compose.x"))
        self.assertIsNone(prove.refused_home_root("/home/x/tmp/crewhub-prove-compose.x"))


SOCKET = "unix:///fake/docker.sock"


class FakeDocker:
    """Stands in for `subprocess.run`: answers every docker and git call of a run and records it with its environment."""

    def __init__(self, up_exit: int = 0, leftover: str = "") -> None:
        self.calls: list[tuple[list[str], dict[str, str] | None]] = []
        self.up_exit = up_exit
        self.leftover = leftover  # "volume": a volume of this project exists already

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs.get("env")))
        out, code = "", 0
        if argv[:2] == ["git", "clone"]:
            os.makedirs(argv[-1])
            Path(argv[-1], ".env.local.example").write_text("CHL_HTTP_PORT=8091\n", encoding="utf-8")
        elif argv[:3] == ["git", "-C", str(prove.ROOT)]:
            out = "0123abcd\n"
        elif argv[:3] == ["docker", "context", "inspect"]:
            out = SOCKET + "\n"
        elif argv[:4] == ["docker", "compose", "ls", "-a"]:
            out = "[]"
        elif argv[0] == "docker" and argv[2] == "ls":
            out = "f00d\n" if argv[1] == self.leftover else ""
        elif argv[:2] == ["docker", "compose"]:
            project = argv[argv.index("--project-name") + 1]
            verb = argv[12]
            if verb == "config":
                ports = [{"host_ip": "127.0.0.1", "published": str(PORT)}]
                out = json.dumps({"name": project, "services": {"web": {"ports": ports}}})
            elif verb == "up":
                code = self.up_exit
        return subprocess.CompletedProcess(argv, code, out, "")


class RunTests(unittest.TestCase):
    def run_main(self, fake: FakeDocker, ready: str | None = None) -> tuple[int, list[str], str]:
        parent = tempfile.TemporaryDirectory()
        self.addCleanup(parent.cleanup)
        folder = os.path.join(os.path.realpath(parent.name), "crewhub-prove-compose.t")
        caller = {"PATH": os.environ.get("PATH", ""), "COMPOSE_PROJECT_NAME": "crewhub-loops", "CHL_STATE_HOME": "/srv/real"}
        out = io.StringIO()
        with (
            patch.dict(os.environ, caller, clear=True),
            patch.object(prove.subprocess, "run", fake),
            patch.object(prove.tempfile, "mkdtemp", lambda prefix: os.makedirs(folder) or folder),
            patch.object(prove.signal, "signal", lambda *_: None),
            patch.object(prove.os, "geteuid", lambda: 1000),
            patch.object(prove.os, "getuid", lambda: 1000),
            patch.object(prove, "_port_busy", lambda _port: False),
            patch.object(prove, "_ready", lambda _port: ready),
            contextlib.redirect_stdout(out),
        ):
            code = prove.main([str(PORT)])
        return code, out.getvalue().splitlines(), folder

    def compose_calls(self, fake: FakeDocker) -> list[list[str]]:
        return [argv for argv, _ in fake.calls if argv[:2] == ["docker", "compose"] and argv[2] != "ls"]

    def test_a_failure_after_the_start_keeps_every_call_on_the_project_and_takes_it_down(self):
        fake = FakeDocker(up_exit=1)
        code, lines, folder = self.run_main(fake)
        self.assertEqual(code, 1)
        self.assertTrue(lines[-1].startswith("PROOF FAILED: compose up exited 1"), lines[-1])
        project = lines[0].removeprefix("project: ")
        clone = os.path.join(folder, "clone")
        fixed = ["docker", "compose", "--project-name", project, "--project-directory", clone,
                 "--env-file", os.path.join(folder, "compose.env"),
                 "-f", os.path.join(clone, "compose.yaml"), "-f", os.path.join(clone, "compose.local.yaml")]  # fmt: skip
        calls = self.compose_calls(fake)
        self.assertEqual([argv[12] for argv in calls], ["config", "build", "up", "logs", "ps", "down"])
        for argv in calls:
            self.assertEqual(argv[:12], fixed)
        self.assertEqual(calls[-1][12:], ["down", "-v", "--rmi", "local"])
        docker = [env for argv, env in fake.calls if argv[0] == "docker"]
        for env in docker:
            self.assertFalse([k for k in env if k.startswith(("COMPOSE_", "CHL_"))])
        for env in docker[1:]:  # after the context was read, every call uses its socket
            self.assertEqual(env["DOCKER_HOST"], SOCKET)
        self.assertTrue(os.path.isfile(os.path.join(folder, "failure.txt")))  # kept for reading

    def test_a_volume_left_by_a_project_of_its_name_is_refused_before_anything_starts(self):
        fake = FakeDocker(leftover="volume")
        code, lines, folder = self.run_main(fake)
        self.assertEqual(code, 1)
        self.assertIn("1 volume(s) of crewhub-prove-compose-", lines[-1])
        self.assertEqual(self.compose_calls(fake), [])
        self.assertFalse([argv for argv, _ in fake.calls if argv[0] == "git"])
        self.assertTrue(os.path.isdir(folder))

    def test_a_pass_takes_the_project_down_and_removes_only_its_own_folder(self):
        fake = FakeDocker()
        code, lines, folder = self.run_main(fake, ready=None)
        self.assertEqual((code, lines[-1]), (0, "PROOF PASSED"))
        self.assertEqual(self.compose_calls(fake)[-1][12:], ["down", "-v", "--rmi", "local"])
        self.assertFalse(os.path.exists(folder))
        self.assertTrue(os.path.isdir(os.path.dirname(folder)))


if __name__ == "__main__":
    unittest.main()
