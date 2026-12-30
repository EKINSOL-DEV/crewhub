"""The issues answer of `gh` is cut down by gh itself (`--jq`), and the reducer gives the SAME result on the cut page as on the raw one. In memory: a fake runner, no real gh, no jq.
The fixture holds a raw page in gh's shape with rows at every edge of the filter, the page the filter makes of it, and the size of the filtered worst page within GitHub's own limits,
all made with gh's OWN engine (gojq inside gh, not another jq); it records the filter and the engine, and the tests pin both, so a fixture made another way fails here until it is
remade on purpose."""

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
    assert FIXTURE["filtered_bytes"] < crewhub.TWG_MAX_BYTES and FIXTURE["worst"]["bytes"] < crewhub.TWG_MAX_BYTES, "the worst page within GitHub's limits must fit the read cap"


def test_the_filter_drops_a_label_with_no_text_and_cuts_no_text():
    """As gh's engine ran it: a label named only with control, format, private-use or separator characters is gone before the 10 are counted, five valid names behind six dropped
    ones all stay, and every title and kept name is EXACTLY the raw one (no text is cut, so the reducer's own cleaning and cuts see what they would see without the filter)."""
    assert FIXTURE["filter"] == crewhub.GH_ISSUES_JQ and FIXTURE["engine"] == ENGINE
    raw, cut = FIXTURE["raw"], FIXTURE["filtered"]
    names = [[label["name"] for label in row["labels"]] for row in cut]
    assert names[4] == ["ordinary", "\U0001f468\u200d\U0001f469\u200d\U0001f467", "\u0301", "  x  ", "tab\tinside", "nb\u00a0sp"]
    assert names[0] == ["a", "b", "c", "d", "e"] and names[1] == [f"l{k:02d}" for k in range(10)]
    assert all(row["title"] == source["title"] for row, source in zip(cut, raw, strict=True))
    assert all(set(kept) <= {label.get("name") for label in source["labels"] if isinstance(label, dict)} for kept, source in zip(names, raw, strict=True) if kept)
    assert names[2] == ["n" * 80] and names[12] == ["a" + " " * 59 + "b"] and cut[12]["title"] == "a" + " " * 599 + "b"
