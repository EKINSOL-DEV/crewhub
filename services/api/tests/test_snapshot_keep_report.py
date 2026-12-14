"""CL-438: `scripts/snapshot-keep-report.py`, the dry-run keep report for the deploy snapshots. Fake folders in a tmp dir only; it
must list candidates only when the milestones list is good, order by the NAME's stamp, and hold no call that removes anything."""

import importlib.util
import os
import re
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "snapshot-keep-report.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("snapshot_keep_report", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def snap(day: int, sha: str = "abcdef0", kind: str = "pre") -> str:
    return (
        f"state-202610{day:02d}-120000-{kind}-{sha}"
        if kind != "pre"
        else f"state-202610{day:02d}-120000-pre-{sha}"
    )


def run(
    tmp: Path, names: list[str], milestones: str | bytes | None, keep: int = 2, just_made: str = ""
) -> tuple[str, str]:
    root = tmp / "b"
    root.mkdir()
    for n in names:
        (root / n).mkdir()
        (root / n / "crewhub.db").write_bytes(b"x" * 10)
    ms = tmp / "milestones.txt"
    if isinstance(milestones, str):
        ms.write_text(milestones)
    elif milestones is not None:
        ms.write_bytes(milestones)
    out = tmp / "report.txt"
    lines = load().report(root, ms, out, keep, just_made)
    return "\n".join(lines), out.read_text() if out.exists() else ""


def candidates(report_file: str) -> list[str]:
    lines = report_file.splitlines()
    start = lines.index("CANDIDATE") + 1
    out: list[str] = []
    for ln in lines[start:]:
        if not ln:
            break
        out.append(Path(ln.split("  ")[0]).name)
    return out


def test_the_oldest_by_name_are_the_candidates_and_an_empty_just_made_means_none(
    tmp_path: Path,
) -> None:
    names = [snap(d) for d in range(1, 6)]
    text, rep = run(
        tmp_path, names, "# the reason sits above a name\n" + snap(1) + "\n", just_made=""
    )
    # day 1 is a milestone; days 4-5 are the newest 2; days 2-3 are candidates
    assert candidates(rep) == [snap(2), snap(3)]
    assert "candidates 2" in text


def test_mtime_does_not_decide(tmp_path: Path) -> None:
    root = tmp_path / "b"
    names = [snap(d) for d in range(1, 5)]
    root.mkdir()
    for n in names:
        (root / n).mkdir()
    os.utime(root / snap(4), (1, 1))  # the NEWEST by name looks the oldest on disk
    ms = tmp_path / "m.txt"
    ms.write_text("state-20261001-120000-pre-abcdef0\n")
    out = tmp_path / "r.txt"
    load().report(root, ms, out, 2, "")
    assert candidates(out.read_text()) == [snap(2)]


@pytest.mark.parametrize(
    "milestones", [None, "", "# only comments\n\n", b"\xff\xfe\x00 not utf-8", "dir"]
)
def test_a_list_that_cannot_be_trusted_means_nothing_may_go(
    tmp_path: Path, milestones: str | bytes | None
) -> None:
    names = [snap(d) for d in range(1, 6)]
    if milestones == "dir":
        (tmp_path / "milestones.txt").mkdir()
        milestones = None
    text, rep = run(tmp_path, names, milestones)
    assert "nothing may go" in text
    assert candidates(rep) == []
    for n in names:
        assert n in rep  # still listed, as kept


def test_a_prefix_of_a_milestone_name_does_not_match(tmp_path: Path) -> None:
    names = [snap(d) for d in range(1, 6)]
    _, rep = run(tmp_path, names, snap(1)[:-2] + "\n" + "state-20261003-120000-pre-abcdef0\n")
    assert candidates(rep) == [
        snap(1),
        snap(2),
    ]  # day 3 is a milestone, the cut-off name matched nothing
    assert "MILESTONES NOT FOUND\n" + snap(1)[:-2] in rep


def test_manual_and_the_outside_names_are_never_candidates(tmp_path: Path) -> None:
    names = [
        snap(1, kind="manual-pre"),
        "state-20261002-120000-pre-abcdef0-manual",
        snap(3),
        snap(4),
        snap(5),
    ]
    names += [
        "KEEP-20261006-before-cli-first",
        "aside-20261006-2318-v53-dfcde13d",
        "env.prod-20261002-073454-pre-cl82",
    ]
    text, rep = run(tmp_path, names, "x-not-there\n")
    assert candidates(rep) == [snap(3)]
    for n in names[:2]:
        assert n in rep.split("CANDIDATE")[0]
    tail = rep.split("OUTSIDE THE RULE (never a candidate)\n", 1)[1]
    assert all(n in tail for n in names[5:])
    assert "1 milestones not found" in text


def test_a_job_that_is_neither_plain_nor_listed_is_kept_as_special(tmp_path: Path) -> None:
    names = ["state-20261001-120000-post-5e5ef32", snap(2), snap(3), snap(4)]
    text, rep = run(tmp_path, names, "state-20261004-120000-pre-abcdef0\n")
    assert candidates(rep) == [snap(2)]
    assert "unlisted special 1" in text


def test_the_script_holds_no_call_that_removes_or_moves_a_snapshot() -> None:
    src = SCRIPT.read_text()
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    assert code.count("os.unlink(") == 1 and "os.unlink(tmp_name)" in code  # only its own temp file
    for word in (
        "rmtree",
        "rmdir",
        "os.remove",
        "shutil",
        "subprocess",
        "os.rename",
        "Path.rename",
        ".rename(",
    ):
        assert word not in code, word
    assert len(re.findall(r"os\.replace\(", code)) == 1


def test_a_name_with_an_impossible_date_is_kept_and_listed_never_a_candidate(
    tmp_path: Path,
) -> None:
    bad = "state-20261399-250000-pre-abcdef0"  # matches the pattern, is not a real date
    text, rep = run(tmp_path, [bad, *[snap(d) for d in range(1, 5)]], "x\n", keep=2)
    assert bad not in candidates(rep)
    assert f"{bad}  ?" in rep.split("KEPT\n", 1)[1].split("\n\n", 1)[0] or bad in rep
    assert "unreadable name 1" in text
    assert candidates(rep) == [snap(1), snap(2)]


def test_the_report_uses_its_own_temp_file_and_leaves_an_old_tmp_link_alone(tmp_path: Path) -> None:
    root = tmp_path / "b"
    (root / snap(1)).mkdir(parents=True)
    ms = tmp_path / "m.txt"
    ms.write_text("x\n")
    precious = tmp_path / "precious.txt"
    precious.write_text("keep me")
    out = tmp_path / "report.txt"
    os.link(
        precious, tmp_path / "report.txt.tmp"
    )  # the old fixed temp name: a link to something else
    load().report(root, ms, out, 30, "")
    assert precious.read_text() == "keep me"
    assert (tmp_path / "report.txt.tmp").read_text() == "keep me"
    assert out.stat().st_mode & 0o777 == 0o600
    left = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert left == ["report.txt.tmp"]
