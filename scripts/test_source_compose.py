"""The Compose proof (scripts/prove_compose.py): a rendered configuration that would act on another project, on shared resources
or outside the proof's temporary folder is refused before anything is built; and a whole run, against a fake `subprocess.run`
and a fake file system (no docker, no git, nothing on disk), keeps every Compose call on its own project with a filtered
environment, refuses what a project of its name left behind, always takes the project down once started, and removes its
temporary folder only after PROOF PASSED.

Run with: python3 -m unittest discover -s scripts -p test_source_compose.py
"""

import contextlib
import copy
import fnmatch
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
        "volumes": {v: {"name": f"{PROJECT}_{v}"} for v in ("chl-state", "chl-uploads", "chl-known")},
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
FAKE_FOLDER = "/home/tester/tmp/crewhub-prove-compose.t"  # never on disk: FakeFiles holds it


class FakeFiles:
    """Stands in for `prove.FILES`: folders and files in memory, every write recorded."""

    def __init__(self) -> None:
        self.dirs: set[str] = set()
        self.text: dict[str, str] = {}
        self.private: set[str] = set()
        self.removed: list[str] = []

    def mkdtemp(self) -> str:
        self.dirs.add(FAKE_FOLDER)
        return FAKE_FOLDER

    def makedirs(self, path: str) -> None:
        self.dirs.add(path)

    def read_text(self, path: str) -> str:
        return self.text[path]

    def write_text(self, path: str, text: str) -> None:
        self.text[path] = text

    def write_private(self, path: str, text: str) -> None:
        assert path not in self.text, path
        self.text[path] = text
        self.private.add(path)

    def rmtree(self, path: str) -> None:
        self.removed.append(path)
        self.dirs = {d for d in self.dirs if not (d == path or d.startswith(path + "/"))}
        self.text = {f: t for f, t in self.text.items() if not f.startswith(path + "/")}


def resource(kind: str, rid: str, project: str = "", name: str = "", intermediate: bool = False) -> dict:
    labels = {prove.LABEL: project} if project else {}
    return {"kind": kind, "id": rid, "labels": labels, "name": name, "intermediate": intermediate}


# Another project's things are always there: a query that lost its filter finds them and refuses the run.
OTHERS = [
    resource("image", "i-other", "crewhub-loops", "crewhub-loops-api"),
    resource("network", "n-other", "crewhub-loops", "crewhub-loops_default"),
    resource("volume", "crewhub-loops_state", "crewhub-loops"),
]


class FakeDocker:
    """Stands in for `subprocess.run`: answers every docker and git call of a run, evaluates the `ls` filters against
    `resources`, and records each call with a copy of its environment."""

    def __init__(self, files: FakeFiles, up_exit: int = 0, leftover=None) -> None:
        self.files = files
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.up_exit = up_exit
        self.leftover = leftover  # a function of the project name: the resource it left behind
        self.resources = list(OTHERS)

    def ls(self, argv: list[str]) -> str:
        kind, filters = argv[1], [argv[i + 1] for i, a in enumerate(argv) if a == "--filter"]
        shown = []
        for r in self.resources:
            if r["kind"] != kind or (r["intermediate"] and "--all" not in argv):
                continue
            for f in filters:
                key, _, value = f.partition("=")
                if key == "label":
                    label, _, want = value.partition("=")
                    if r["labels"].get(label) != want:
                        break
                elif key == "reference":
                    if not fnmatch.fnmatchcase(r["name"], value):
                        break
                else:
                    raise AssertionError(f"a filter the fake does not know: {f}")
            else:
                shown.append(r["id"])
        return "".join(f"{i}\n" for i in shown)

    def __call__(self, argv, **kwargs):
        env = dict(kwargs.get("env") or {})
        self.calls.append((list(argv), env))
        out, code = "", 0
        if argv[:2] == ["git", "clone"]:
            self.files.dirs.add(argv[-1])
            self.files.text[os.path.join(argv[-1], ".env.local.example")] = "CHL_HTTP_PORT=8091\n"
        elif argv[:3] == ["git", "-C", str(prove.ROOT)]:
            out = "0123abcd\n"
        elif argv[:3] == ["docker", "context", "inspect"]:
            out = SOCKET + "\n"
        elif argv[:4] == ["docker", "compose", "ls", "-a"]:
            out = "[]"
        elif argv[0] == "docker" and argv[2] == "ls":
            out = self.ls(argv)
        elif argv[:2] == ["docker", "compose"]:
            project = argv[argv.index("--project-name") + 1]
            verb = argv[12]
            if verb == "config":
                ports = [{"host_ip": "127.0.0.1", "published": str(PORT)}]
                out = json.dumps({"name": project, "services": {"web": {"ports": ports}}})
            elif verb == "up":
                code = self.up_exit
        return subprocess.CompletedProcess(argv, code, out, "")


# What a project of the run's name may have left behind, one per kind the proof looks for.
LEFTOVERS = {
    "an image with its label": (lambda p: resource("image", "i-1", p, "something-else"), "1 image(s) of "),
    "an intermediate image with its label": (lambda p: resource("image", "i-2", p, "", intermediate=True), "1 image(s) of "),
    "an image by its default name": (lambda p: resource("image", "i-3", "", f"{p}-api"), "1 image(s) of "),
    "an image by both": (lambda p: resource("image", "i-4", p, f"{p}-web"), "1 image(s) of "),
    "a network with its label": (lambda p: resource("network", "n-1", p, f"{p}_default"), "1 network(s) of "),
    "a volume with its label": (lambda p: resource("volume", f"{p}_state", p), "1 volume(s) of "),
}


class RunTests(unittest.TestCase):
    def run_main(self, fake: FakeDocker, files: FakeFiles, ready: str | None = None) -> tuple[int, list[str]]:
        caller = {"PATH": "/usr/bin", "COMPOSE_PROJECT_NAME": "crewhub-loops", "CHL_STATE_HOME": "/srv/real", "DOCKER_CONTEXT": "elsewhere"}
        project = "crewhub-prove-compose-0a1b2c3d"
        fake.printed_project = project
        if fake.leftover is not None:
            fake.resources.append(fake.leftover(project))
        out = io.StringIO()
        with (
            patch.dict(os.environ, caller, clear=True),
            patch.object(prove, "FILES", files),
            patch.object(prove, "new_project", lambda: project),
            patch.object(prove.subprocess, "run", fake),
            patch.object(prove.signal, "signal", lambda *_: None),
            patch.object(prove.os, "geteuid", lambda: 1000),
            patch.object(prove.os, "getuid", lambda: 1000),
            patch.object(prove, "_port_busy", lambda _port: False),
            patch.object(prove, "_ready", lambda _port: ready),
            contextlib.redirect_stdout(out),
        ):
            code = prove.main([str(PORT)])
        return code, out.getvalue().splitlines()

    def compose_calls(self, fake: FakeDocker) -> list[list[str]]:
        return [argv for argv, _ in fake.calls if argv[:2] == ["docker", "compose"] and argv[2] != "ls"]

    def test_a_failure_after_the_start_keeps_every_call_on_the_project_and_takes_it_down(self):
        files = FakeFiles()
        fake = FakeDocker(files, up_exit=1)
        code, lines = self.run_main(fake, files)
        self.assertEqual(code, 1)
        self.assertTrue(lines[-1].startswith("PROOF FAILED: compose up exited 1"), lines[-1])
        project, clone = fake.printed_project, f"{FAKE_FOLDER}/clone"
        fixed = ["docker", "compose", "--project-name", project, "--project-directory", clone,
                 "--env-file", f"{FAKE_FOLDER}/compose.env",
                 "-f", f"{clone}/compose.yaml", "-f", f"{clone}/compose.local.yaml"]  # fmt: skip
        calls = self.compose_calls(fake)
        self.assertEqual([argv[12] for argv in calls], ["config", "build", "up", "logs", "ps", "down"])
        for argv in calls:
            self.assertEqual(argv[:12], fixed)
        self.assertEqual(calls[-1][12:], ["down", "-v", "--rmi", "local"])
        docker = [env for argv, env in fake.calls if argv[0] == "docker"]
        for env in docker:  # each call's own environment, as it was at the call
            self.assertFalse([k for k in env if k.startswith(("COMPOSE_", "CHL_"))])
        self.assertNotIn("DOCKER_HOST", docker[0])  # the context is read first
        for env in docker[1:]:  # then every call uses its socket, and no context can move it
            self.assertEqual(env["DOCKER_HOST"], SOCKET)
            self.assertNotIn("DOCKER_CONTEXT", env)
        self.assertIn(f"CHL_STATE_HOME={FAKE_FOLDER}/state-home", files.text[f"{FAKE_FOLDER}/compose.env"].splitlines())
        self.assertEqual(files.private, {f"{FAKE_FOLDER}/failure.txt"})  # kept for reading
        self.assertEqual(files.removed, [])

    def test_what_a_project_of_its_name_left_behind_is_refused_before_anything_starts(self):
        for name, (left, words) in LEFTOVERS.items():
            with self.subTest(name):
                files = FakeFiles()
                fake = FakeDocker(files, leftover=left)
                code, lines = self.run_main(fake, files)
                self.assertEqual(code, 1)
                self.assertIn(f"already there: {words}{fake.printed_project}", lines[-1])
                self.assertEqual(self.compose_calls(fake), [])
                self.assertFalse([argv for argv, _ in fake.calls if argv[0] == "git"])
                self.assertEqual((files.text, files.removed), ({}, []))

    def test_a_pass_takes_the_project_down_and_removes_only_its_own_folder(self):
        files = FakeFiles()
        fake = FakeDocker(files)  # another project's image, network and volume are there, and do not count
        code, lines = self.run_main(fake, files, ready=None)
        self.assertEqual((code, lines[-1]), (0, "PROOF PASSED"))
        self.assertEqual(self.compose_calls(fake)[-1][12:], ["down", "-v", "--rmi", "local"])
        self.assertEqual(files.removed, [FAKE_FOLDER])
        self.assertEqual((files.dirs, files.text), (set(), {}))


class GuideTests(unittest.TestCase):
    def test_the_folders_of_the_guide_are_closed_to_the_group_also_with_a_loose_umask(self):
        """The server refuses to start on a `run` that the group may write in."""
        guide = (Path(__file__).parents[1] / "docs/compose.md").read_text(encoding="utf-8")
        lines = guide.split("## 3. Make the state folders")[1].split("```sh\n")[1].split("```")[0]
        with tempfile.TemporaryDirectory(prefix="guide-") as home:
            subprocess.run(["/bin/sh", "-ec", f"umask 0002\n{lines}"], env={"HOME": home, "PATH": "/usr/bin:/bin"}, check=True)
            run = Path(home, ".local/state/crewhub-loops/run")
            self.assertEqual(run.stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
