"""The issues answer of `gh` is cut down by gh itself (`--jq`), and the reducer gives the SAME result on the cut page as on the raw one. In memory: a fake runner, no real gh, no jq.
The fixture holds a raw page in gh's shape, the page the filter makes of it (made once with jq) and the filter it was made with, which must still be the one the argv carries."""

import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("crewhub_issues_jq", HERE / "crewhub.py")
assert spec and spec.loader
crewhub = importlib.util.module_from_spec(spec)
sys.modules["crewhub_issues_jq"] = crewhub
spec.loader.exec_module(crewhub)

FIXTURE = json.loads((HERE / "fixtures" / "gh_issues_jq.json").read_text(encoding="utf-8"))


def test_issues_argv_carries_the_jq_filter_and_the_reducer_gives_the_same_result_on_the_cut_page(monkeypatch):
    assert FIXTURE["filter"] == crewhub.GH_ISSUES_JQ, "the cut page was made with another filter: remake the fixture"
    monkeypatch.setattr(crewhub, "find_gh", lambda: "/gh")
    monkeypatch.setattr(crewhub, "gh_environment", lambda: {})
    cut = json.dumps(FIXTURE["filtered"]).encode()
    argvs: list[list[str]] = []

    def run(argv, env=None):
        argvs.append(argv)
        return "ok", cut, 0

    word, result = crewhub.run_gh_issues({"owner": "o", "repo": "r"}, run)
    assert argvs[0][-2:] == ["--jq", crewhub.GH_ISSUES_JQ]
    assert argvs[0][argvs[0].index("--json") + 1] == crewhub.GH_ISSUE_FIELDS
    assert word == "ok" and result is not None and len(result["issues"]) == 30
    assert result == crewhub.reduce_gh_issues(json.dumps(FIXTURE["raw"]).encode(), "o", "r")
