"""CL-528: the project-lead skill is installed after the clone, not into a root folder whose clone is still to come. In memory: a temp HOME, a fake API answer, no real tool (login_api and the skill install are replaced)."""

import importlib.util
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("crewhub_cl528v2", HERE / "crewhub.py")
assert spec and spec.loader
crewhub = importlib.util.module_from_spec(spec)
sys.modules["crewhub_cl528v2"] = crewhub
spec.loader.exec_module(crewhub)

NAME = crewhub.PROJECT_LEAD_SKILL


class FakeApi:
    def __init__(self, answer, folder=""):
        self.answer = answer
        self.folder = folder

    def request(self, method, path, *_a, **_k):
        assert method == "GET" and path in ("/api/projects/web/start", f"/api/projects/by-root?folder={self.folder}")  # the test folder is its own realpath: one value
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = home / "web"
    root.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    seen = {"installed": [], "lines": [], "api": None}
    monkeypatch.setattr(crewhub, "login_api", lambda: (FakeApi(seen["api"], str(root)), {}))
    monkeypatch.setattr(crewhub, "install_project_lead_skill", lambda kind, cwd: (seen["installed"].append(cwd) or ("ok", "installed")))
    monkeypatch.setattr(crewhub, "err_line", seen["lines"].append)
    return root, seen


def run_hook(root, seen, answer):
    seen["api"] = answer
    crewhub._project_lead_hook("claude", str(root), None, "web", "web-lead")()


def test_skill_waits_for_the_clone(world, monkeypatch):
    root, seen = world
    # (a) a pending start and the folder is the root: no skill, the line said
    run_hook(root, seen, {"start": {"state": "pending", "root_folder": str(root)}})
    assert seen["installed"] == [] and any("installed after the clone: run crewhub lead start web-lead once the project is cloned" in line for line in seen["lines"])
    # (b) a cloned start: installed as today
    run_hook(root, seen, {"start": {"state": "cloned", "root_folder": str(root)}})
    assert seen["installed"] == [str(root)]
    # (c) the start cannot be read: fail closed, not installed, the reason said
    seen["lines"].clear()
    run_hook(root, seen, crewhub.CliError("boom", crewhub.EXIT_ERROR))
    assert seen["installed"] == [str(root)] and any("cannot be read" in line for line in seen["lines"])
    # (e) no --project: the server says which project has this folder as its root (one match or none)
    seen["lines"].clear()
    seen["api"] = {"match": {"slug": "web", "startState": "pending"}}
    crewhub._project_lead_hook("claude", str(root), None, None, "web-lead")()
    assert seen["installed"] == [str(root)] and any("web is not cloned yet" in line for line in seen["lines"])
    for answer in ({"match": None}, {"match": {"slug": "web", "startState": "cloned"}}):
        seen["api"] = answer
        crewhub._project_lead_hook("claude", str(root), None, None, "web-lead")()
    assert seen["installed"] == [str(root)] * 3
    seen["api"] = crewhub.CliError("ambiguous_root", crewhub.EXIT_ERROR)  # fail closed: no login, a refusal, an ambiguous root
    crewhub._project_lead_hook("claude", str(root), None, None, "web-lead")()
    assert seen["installed"] == [str(root)] * 3 and any("cannot be read which project" in line for line in seen["lines"])
    # (g) any other shape is "not understood": held back, never installed, never raises
    seen["installed"].clear()
    seen["lines"].clear()
    odd_start = [{}, [], {"start": []}, {"start": {}}, {"start": {"state": "bogus", "root_folder": str(root)}}, {"start": {"state": "pending"}}]
    odd_root = [{}, [], {"match": []}, {"match": {}}, {"match": {"slug": "web"}}, {"match": {"slug": "web", "startState": "bogus"}}, {"match": {"slug": 3, "startState": None}}, {"match": None, "x": 1}]
    for answer in odd_start:
        seen["api"] = answer
        crewhub._project_lead_hook("claude", str(root), None, "web", "web-lead")()
    for answer in odd_root:
        seen["api"] = answer
        crewhub._project_lead_hook("claude", str(root), None, None, "web-lead")()
    assert seen["installed"] == [] and sum("not understood" in line for line in seen["lines"]) == len(odd_start) + len(odd_root)
    seen["api"] = {"start": None}
    crewhub._project_lead_hook("claude", str(root), None, "web", "web-lead")()
    seen["api"] = {"start": {"state": "pending", "root_folder": "/elsewhere"}}
    crewhub._project_lead_hook("claude", str(root), None, "web", "web-lead")()
    assert seen["installed"] == [str(root)] * 2
    seen["installed"].clear()
    # (f) no login: the read cannot be made and the folder decides, read-only: empty = held, a .git or other files = installed
    def no_login():
        raise crewhub.CliError("no login", crewhub.EXIT_AUTH)

    monkeypatch.setattr(crewhub, "login_api", no_login)
    seen["installed"].clear()
    seen["lines"].clear()
    crewhub._project_lead_hook("claude", str(root), None, None, "web-lead")()
    assert seen["installed"] == [] and any("a clone may still come" in line for line in seen["lines"])
    (root / ".git").mkdir()
    crewhub._project_lead_hook("claude", str(root), None, None, "web-lead")()
    (root / ".git").rmdir()
    (root / "notes.txt").write_text("mine")
    crewhub._project_lead_hook("claude", str(root), None, None, "web-lead")()
    assert seen["installed"] == [str(root)] * 2
    (root / "notes.txt").unlink()
    # (d) the not_empty sentence for a root with only our skill; any other content: today's sentence
    skill = root / ".claude" / "skills" / NAME
    skill.mkdir(parents=True)
    (skill / ".crewhub-skill.json").write_text("{}")
    assert crewhub.clone_sentence("not_empty", str(root)) == crewhub.SKILL_ONLY_SENTENCE.format(folder=str(root))
    (root / "notes.txt").write_text("mine")
    assert crewhub.clone_sentence("not_empty", str(root)) == crewhub.CLONE_SENTENCES["not_empty"].format(folder=str(root))
