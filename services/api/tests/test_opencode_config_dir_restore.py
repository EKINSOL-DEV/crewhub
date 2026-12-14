"""CL-770 (4 of 4), in memory: the restore helper keeps an opencode lane's settings folder only through the start's own folder judge
(`refuse_program_dir("opencode", ...)`, as CODEX_HOME: never the looser path check). A key-shaped value never reaches the judge; a relative one
is refused. No herdr, no opencode: the judge is a fake that records each call, then crewhub.py's own (loaded once)."""

from pathlib import Path

import pytest

from test_lane_program_dir import restore
from test_start_proof import load_crewhub

CLI = vars(load_crewhub())
ROW = "OPENCODE_CONFIG_DIR={}"
REFUSED = r"invalid environment \(OPENCODE_CONFIG_DIR\)"


def test_a_restored_opencode_folder_goes_through_the_starts_folder_judge_and_a_relative_or_key_shaped_one_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = str(tmp_path / "home" / ".opencode-two")
    asked: list[tuple[str, str]] = []
    answer: list[str | None] = [None]

    def judge(kind: str, value: str) -> str | None:
        asked.append((kind, value))
        return answer[0]

    monkeypatch.setattr(restore, "client", lambda: {**CLI, "refuse_program_dir": judge})
    # the judge accepts: kept
    assert restore.environment(ROW.format(folder)) == [ROW.format(folder)]
    assert asked == [("opencode", folder)]
    answer[0] = "the folder is not safe; nothing was started"
    with pytest.raises(restore.Refused, match=REFUSED):  # the judge refuses: refused
        restore.environment(ROW.format(folder))
    assert asked[-1] == ("opencode", folder)
    answer[0], asked[:] = None, []
    # key-shaped: refused before the judge is asked
    key = "sk-" + "abcdefgh12345678"
    with pytest.raises(restore.Refused, match=REFUSED):
        restore.environment(ROW.format(f"{folder}/{key}"))
    assert asked == []
    # the start's real judge refuses a relative folder
    monkeypatch.setattr(restore, "client", lambda: CLI)
    for value in (".opencode-two", "relative/.opencode-two"):
        with pytest.raises(restore.Refused, match=REFUSED):
            restore.environment(ROW.format(value))
