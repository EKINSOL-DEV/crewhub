"""CL-709: the helper files of `clients/crewhub.py` are loaded by ONE loader (`load_helper`), from the REAL folder fixed at start, by hostpath.py's own
file rule. Three cases, the ticket's: a helper from the fixed folder loads; a helper reached only through a link flipped after start is NOT taken (the old
release's own helper runs); a helper the file rule refuses is refused with the sentence, never run.

The loader's own lines are cut from the text and run (executing the whole 14,000-line script costs 150 ms), in the test's own folder: no real install,
no program started. The last two cases (the outside review, #1504) are about what CALLERS do with a refusal, so they run the loaded script once (`load_crewhub`, shared
by the file), with fakes for the API: a gone release reaches the host watch's outer loop (code 3, no request answered); a refused sibling on the
service road ends in one sentence (exit 3, no traceback)."""

import errno
import fcntl
import os
import re
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"
NAMES = (
    "ancestor_writable_ok",
    "_FolderRefused",
    "_FolderGone",
    "_this_file_real",
    "_judge_folder",
    "_read_checked",
    "CliError",
    "HelperRefused",
    "load_helper",
)


def loader(file: str) -> dict[str, Any]:
    """The loader's definitions, cut from the script, run with `__file__` = `file`; `_REAL` fixed from it, as the script does at start."""
    text = SCRIPT.read_text()
    scope: dict[str, Any] = {
        "__file__": file,
        "os": os,
        "sys": sys,
        "stat": stat,
        "errno": errno,
        "fcntl": fcntl,
        "Any": Any,
        "EXIT_ERROR": 1,
        "EXIT_AUTH": 3,
    }
    for name in NAMES:
        found = re.search(rf"^(?:def|class) {name}\b.*?(?=^\S)", text, re.M | re.S)
        assert found is not None, name
        exec(found.group(0), scope)  # noqa: S102
    gone = re.search(r"^HELPER_GONE = .*$", text, re.M)
    assert gone is not None
    exec(gone.group(0), scope)  # noqa: S102
    scope["_REAL"] = scope["_this_file_real"]()
    return scope


def release(root: Path, tag: str, helper: str) -> Path:
    clients = root / "releases" / tag / "clients"
    clients.mkdir(parents=True)
    (clients / "crewhub.py").write_text("")
    (clients / "crewhub_x.py").write_text(helper)
    for path in (clients, clients.parent, clients.parent.parent):
        path.chmod(0o700)
    return clients


def run(scope: dict[str, Any]) -> Any:
    module, code = scope["load_helper"]("crewhub_x")
    exec(code, module.__dict__)  # noqa: S102
    return module


def test_a_helper_comes_from_the_folder_fixed_at_start_never_through_a_flipped_link(
    tmp_path: Path,
) -> None:
    one = release(tmp_path, "v1", "WHO = 'release 1'\n")
    release(tmp_path, "v2", "WHO = 'release 2'\n")
    (tmp_path / "current").symlink_to("releases/v1")
    scope = loader(
        str(tmp_path / "current" / "clients" / "crewhub.py")
    )  # started through the link, as the wrapper and the host watch's unit start it
    assert scope["_REAL"] == str(one / "crewhub.py")
    assert run(scope).WHO == "release 1"  # 1. the fixed folder's helper loads
    (tmp_path / "next").symlink_to("releases/v2")
    os.replace(tmp_path / "next", tmp_path / "current")  # an update flips the link
    module = run(scope)
    assert module.WHO == "release 1" and module.__file__ == str(
        one / "crewhub_x.py"
    )  # 2. the late load still takes ITS OWN release's helper


def test_a_helper_the_file_rule_refuses_is_refused_with_the_sentence_never_run(
    tmp_path: Path,
) -> None:
    one = release(tmp_path, "v1", "raise SystemExit('it ran')\n")
    scope = loader(str(one / "crewhub.py"))
    (one / "crewhub_x.py").chmod(0o666)
    with pytest.raises(scope["HelperRefused"]) as refused:
        scope["load_helper"]("crewhub_x")
    assert (
        str(refused.value)
        == f"{one}/crewhub_x.py is not a plain file of ours (or root's), with one name, that others cannot write: refused"
    )
    assert refused.value.code == 3  # the exit code a missing helper always had


def test_a_gone_release_ends_the_host_watch_with_code_3_and_answers_no_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_start_proof import load_crewhub

    cli = load_crewhub()
    cli.START_DRAIN.stop.clear()
    config = tmp_path / "config"
    config.mkdir(mode=0o700)
    (config / "lane.toml").write_text("")  # there: the watch loads its lane helper to judge it
    monkeypatch.setenv("CHL_HOST_CONFIG_DIR", str(config))
    monkeypatch.setattr(
        cli, "_REAL", str(tmp_path / "releases" / "gone" / "clients" / "crewhub.py")
    )  # the release it was started from: gone
    monkeypatch.setattr(cli, "_LANE_MODULE", None)
    monkeypatch.delitem(sys.modules, "crewhub_lane", raising=False)
    posted: list[Any] = []

    class Api:
        host_id = "hs_0123456789AB"

        def request(self, method: str, path: str, body: Any = None, *a: Any, **k: Any) -> Any:
            if method == "GET":
                return {
                    "requests": [
                        {
                            "id": "ls_0123456789AB",
                            "agent": "boing",
                            "lane": {"kind": "claude"},
                            "firstKey": False,
                        }
                    ]
                }
            posted.append(body)
            return {}

    args = type("Args", (), {"once": True})()
    with pytest.raises(cli.HelperRefused) as gone:
        cli.host_watch_loop(Api(), args, 1.0, 1.0, None)
    assert (
        str(gone.value) == cli.HELPER_GONE and gone.value.code == 3 and posted == []
    )  # never answered `no_lane`


def test_a_refused_sibling_on_the_service_road_ends_in_one_sentence_and_exit_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from test_start_proof import load_crewhub

    cli = load_crewhub()
    clients = tmp_path / "clients"
    clients.mkdir(mode=0o700)
    (clients / "service_cmd.py").write_text("raise SystemExit('it ran')\n")
    (clients / "service_cmd.py").chmod(0o666)
    monkeypatch.setattr(cli, "_REAL", str(clients / "crewhub.py"))
    monkeypatch.delitem(sys.modules, "service_cmd", raising=False)
    assert cli.main(["service", "status"]) == 3
    assert (
        capsys.readouterr().err
        == f"crewhub: {clients}/service_cmd.py is not a plain file of ours (or root's), with one name, that others cannot write: refused\n"
    )
    assert "service_cmd" not in sys.modules
