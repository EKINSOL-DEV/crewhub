"""CL-888: the commits answer of `gh` is cut down by gh itself (`--jq`), so one page stays far under the 256 KiB read cap, and the reducer still gives 30 rows. In memory: a fake runner, no real gh."""

import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("crewhub_cl888", HERE / "crewhub.py")
assert spec and spec.loader
crewhub = importlib.util.module_from_spec(spec)
sys.modules["crewhub_cl888"] = crewhub
spec.loader.exec_module(crewhub)


def test_commits_argv_carries_the_jq_filter_and_thirty_rows_come_out(monkeypatch):
    monkeypatch.setattr(crewhub, "find_gh", lambda: "/gh")
    monkeypatch.setattr(crewhub, "gh_environment", lambda: {})
    page = [{"sha": f"{i:040x}", "commit": {"message": f"change {i}", "author": {"name": "A", "date": "2026-12-19T10:00:00Z"}}, "author": {"login": "a"}} for i in range(30)]
    body = json.dumps(page).encode()
    argvs: list[list[str]] = []

    def run(argv, env=None):
        argvs.append(argv)
        return "ok", body, 0

    word, result = crewhub.run_gh_commits({"owner": "EKINSOL-DEV", "repo": "crewhub", "branch": "develop", "page": "1"}, run)
    assert word == "ok" and result is not None and len(result["commits"]) == 30
    assert argvs[0][-2:] == ["--jq", crewhub.GH_COMMITS_JQ]

    word, result = crewhub.run_gh_search({"owner": "EKINSOL-DEV", "repo": "crewhub", "key": "CL-888"}, lambda argv, env=None: (argvs.append(argv) or ("ok", body if argv[2] == "commits" else b"[]", 0)))
    assert word == "ok" and result is not None and len(result["commits"]) == 30
    commits_argv = next(a for a in argvs[1:] if a[2] == "commits")
    assert commits_argv[commits_argv.index("--jq") + 1] == crewhub.GH_COMMITS_JQ and commits_argv.index("--jq") < commits_argv.index("--")
