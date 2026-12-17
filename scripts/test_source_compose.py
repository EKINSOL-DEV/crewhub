"""The Compose proof's config check (scripts/prove_compose.py): a rendered configuration that would act on another project, on
shared resources or outside the proof's temporary folder is refused before anything is built. In memory: no docker, no file.

Run with: python3 -m unittest discover -s scripts -p test_source_compose.py
"""

import copy
import importlib.util
import os
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
