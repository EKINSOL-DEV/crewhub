"""The Compose proof's config check (scripts/prove_compose.py): a rendered configuration that would act on another project or
outside the proof's temporary folder is refused before anything is built. In memory: no docker, no file.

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


def rendered(project: str = prove.PROJECT) -> dict:
    """What `docker compose config --format json` gives for the two files, in the parts the check reads."""
    bind = lambda sub, target: {"type": "bind", "source": f"{FOLDER}/state-home/{sub}", "target": target}  # noqa: E731
    return {
        "name": project,
        "services": {
            "api": {"volumes": [bind("state", "/state"), bind("uploads", "/data/uploads"), bind("run", "/run/crewhub-loops")]},
            "web": {"ports": [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 8080, "published": str(PORT), "protocol": "tcp"}]},
        },
        "networks": {"default": {"name": f"{project}_default"}},
        "volumes": {"chl-state": {"name": f"{project}_chl-state"}, "chl-uploads": {"name": f"{project}_chl-uploads"}},
    }


class ConfigCheckTests(unittest.TestCase):
    def test_another_project_or_a_bind_outside_the_folder_is_refused(self):
        self.assertEqual(prove.judge_config(rendered(), prove.PROJECT, PORT, FOLDER), [])
        other = prove.judge_config(rendered("crewhub-loops"), prove.PROJECT, PORT, FOLDER)
        self.assertTrue(any("not 'crewhub-prove-compose'" in p for p in other), other)
        self.assertTrue(any("start with crewhub-loops" in p for p in other), other)
        outside = copy.deepcopy(rendered())
        outside["services"]["api"]["volumes"][0]["source"] = "/home/someone/.local/state/crewhub-loops/state"
        problems = prove.judge_config(outside, prove.PROJECT, PORT, FOLDER)
        self.assertTrue(any("outside the temporary folder" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
