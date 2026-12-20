"""The issues answer of `gh` is cut down by gh itself (`--jq`), and the reducer gives the SAME result on the cut page as on the raw one. In memory: a fake runner, no real gh, no jq.
The fixture holds a raw page in gh's shape with rows at every bound of the filter, the page the filter makes of it, and the size of the filtered very worst page, all made with gh's
OWN engine (gojq inside gh, not another jq); it records the filter and the engine, and the tests pin both, so a fixture made another way fails here until it is remade on purpose."""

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
ENGINE = "gh 2.101.0 (go1.27.1, github.com/itchyny/gojq v0.12.19, github.com/cli/go-gh/v2 v2.16.1)"


def test_issues_argv_carries_the_jq_filter_and_the_reducer_gives_the_same_result_on_the_cut_page(monkeypatch):
    assert FIXTURE["filter"] == crewhub.GH_ISSUES_JQ and FIXTURE["engine"] == ENGINE, "the fixture was made with another filter or engine: remake it"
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
    assert word == "ok" and result is not None and len(result["issues"]) == 28, "two rows have no title that is text"
    assert result == crewhub.reduce_gh_issues(json.dumps(FIXTURE["raw"]).encode(), "o", "r")
    assert FIXTURE["filtered_bytes"] < crewhub.TWG_MAX_BYTES and FIXTURE["worst"]["bytes"] < crewhub.TWG_MAX_BYTES, "the very worst page must fit the read cap"


def test_the_filter_drops_a_label_of_only_c_and_z_characters_and_keeps_an_ordinary_one():
    """As gh's engine ran it: a name of only control, format, private-use and separator characters is gone before the 10 are counted; an ordinary name, an emoji, a lone
    combining mark and a name with spaces stay (cleaned as the reducer cleans); five valid names behind six dropped ones all stay."""
    assert FIXTURE["filter"] == crewhub.GH_ISSUES_JQ and FIXTURE["engine"] == ENGINE
    names = [[label["name"] for label in row["labels"]] for row in FIXTURE["filtered"]]
    assert names[4] == ["ordinary", "\U0001f468\U0001f469\U0001f467", "́", "x", "tabinside", "nbsp"]
    assert names[0] == ["a", "b", "c", "d", "e"]
    assert names[1] == [f"l{k:02d}" for k in range(10)] and names[2] == ["n" * 60] and names[3] == ["abc"]
