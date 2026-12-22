"""Small synthetic snapshots. No database or fixture is opened on disk."""

import io
import json
import sqlite3
import stat
import sys
from contextlib import closing
from copy import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import offline_evidence as offline  # noqa: E402

sys.path.pop(0)


@pytest.fixture(scope="module")
def sample():
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(offline.example())
        db.execute("DELETE FROM builtin_shadow WHERE boot_id=1")
        db.executemany(
            "INSERT INTO builtin_shadow VALUES (1,'watchdog-nudge',?,?,'equal',1)",
            [
                (hook, kind)
                for hook, kinds in offline.evidence.REQUIRED_COVERAGE.items()
                for kind in kinds
            ],
        )
        db.commit()
        return db.serialize()


def change(sample, sql):
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(sample)
        db.executescript(sql)
        return db.serialize()


def test_example_separates_historical_coverage_from_drain_and_differences(capsys, monkeypatch):
    assert offline.main(["--example"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert "No plugin executed" in report["scope"]
    watch = report["watchdog"]
    assert watch["has_run"] and watch["has_window"] and not watch["historical_window_passes"]
    assert watch["required"] == 26 and watch["covered"] == 4 and watch["limit"]
    assert not watch["non_equal"] and len(watch["missing_coverage"]) == 22
    release = report["release_report"]
    assert not {"latest_boot", "window_start", "boot_id"}.intersection(watch | release)
    assert release["drain_confirmed"] and release["compared"] == 3
    assert release["by_variant"]["full"]["equal"] == 1
    assert release["by_variant"]["keys_only"]["equal"] == 1
    assert release["by_variant"]["keys_only"]["differ"] == 1
    assert "ready" not in release

    assert offline.main(["--help"]) == 0
    assert capsys.readouterr().out.startswith("Usage:")
    assert offline.main([]) == 2
    usage = capsys.readouterr()
    assert not usage.out and usage.err.startswith("Usage:")

    def broken():
        raise ValueError("private diagnostic")

    with monkeypatch.context() as patch:
        patch.setattr(offline, "example", broken)
        assert offline.main(["--example"]) == 1
    for fault in (lambda _: {"limit": object()}, lambda _: {}["private diagnostic"]):
        with monkeypatch.context() as patch:
            patch.setattr(offline, "summarize", fault)
            assert offline.main(["--example"]) == 1
    failed = capsys.readouterr()
    assert not failed.out and "private diagnostic" not in failed.err
    assert failed.err.count("Could not produce") == 3


def test_open_tainted_or_absent_runs_cannot_borrow_old_results(sample):
    opened = change(
        sample,
        """
        INSERT INTO builtin_shadow_boots VALUES (3,'watchdog-nudge',NULL,NULL);
        INSERT INTO builtin_shadow_boots VALUES (4,'release-report',NULL,NULL);
    """,
    )
    report = offline.summarize(opened)
    assert not report["watchdog"]["has_window"]
    assert report["watchdog"]["stopped"] is False
    assert report["watchdog"]["covered"] == 0
    assert len(report["watchdog"]["missing_coverage"]) == 26
    assert not report["release_report"]["drain_confirmed"]
    tainted = change(
        sample,
        """
        UPDATE builtin_shadow SET outcome='differ' WHERE hook='delivery_check';
        INSERT INTO builtin_shadow_taints VALUES (1,'watchdog-nudge');
        INSERT INTO builtin_shadow_taints VALUES (2,'release-report');
    """,
    )
    report = offline.summarize(tainted)
    assert not report["watchdog"]["historical_window_passes"]
    assert report["watchdog"]["taints"] == 1
    assert not report["watchdog"]["has_window"] and not report["watchdog"]["non_equal"]
    assert "non_equal omits differences from excluded runs" in report["scope"]
    assert report["watchdog"]["covered"] == 0
    assert len(report["watchdog"]["missing_coverage"]) == 26
    assert not report["release_report"]["drain_confirmed"]
    empty = change(sample, "DELETE FROM builtin_shadow; DELETE FROM builtin_shadow_boots;")
    report = offline.summarize(empty)
    assert not report["watchdog"]["has_run"]
    assert report["watchdog"]["covered"] == 0 and report["release_report"] is None


def test_partial_window_preserves_reasons_and_aggregate_planned_coverage(sample):
    data = change(
        sample,
        """
        DELETE FROM builtin_shadow
        WHERE kind IN ('nudge','planned_early_agent','planned_early_coord');
        UPDATE builtin_shadow SET kind='planned_due_both' WHERE kind='planned';
        UPDATE builtin_shadow SET outcome='differ' WHERE kind='attention' AND hook='delivery_check';
        UPDATE builtin_shadow SET outcome='skipped' WHERE kind='full';
    """,
    )
    report = offline.summarize(data)
    watch = report["watchdog"]
    assert not watch["historical_window_passes"]
    assert watch["missing_coverage"] == (("on_observation", "nudge"),)
    assert watch["non_equal"] == (("delivery_check", "attention", "differ"),)
    assert report["release_report"]["compared"] == 2
    assert not report["release_report"]["drain_confirmed"]


def test_unrecognized_records_schema_or_owner_are_refused_without_output(sample):
    for sql in (
        "CREATE TABLE unrelated (extra TEXT)",
        "PRAGMA application_id=0",
        "PRAGMA user_version=9",
        "UPDATE builtin_shadow SET count=0",
        "UPDATE builtin_shadow SET count=9223372036854775807 WHERE boot_id=2",
        "UPDATE builtin_shadow SET outcome='unrecognized'",
        "UPDATE builtin_shadow SET kind='unrecognized'",
        "UPDATE builtin_shadow SET boot_id=1 WHERE boot_id=2",
        "INSERT INTO builtin_shadow_taints VALUES (3,'watchdog-nudge')",
    ):
        with pytest.raises(ValueError):
            offline.summarize(change(sample, sql))
    full = change(
        sample,
        """
        WITH RECURSIVE seq(id) AS (VALUES(3) UNION ALL SELECT id+1 FROM seq WHERE id < 512)
        INSERT INTO builtin_shadow_boots SELECT id,'watchdog-nudge',1,NULL FROM seq;
        """,
    )
    assert offline.summarize(full)["watchdog"]["has_run"]
    with pytest.raises(ValueError):
        offline.summarize(
            change(full, "INSERT INTO builtin_shadow_boots VALUES (513,'watchdog-nudge',1,NULL)")
        )
    for raw in (sample[:18] + b"\x02\x02" + sample[20:], sample[:-1], bytearray(sample)):
        with pytest.raises(ValueError):
            offline.summarize(raw)


def test_sealed_input_only_no_path_or_data_in_refusal(sample, monkeypatch, capsys):
    name = "example.synthetic.sqlite"
    info = SimpleNamespace(
        st_mode=stat.S_IFREG | 0o400,
        st_dev=1,
        st_ino=2,
        st_nlink=1,
        st_mtime_ns=1,
        st_ctime_ns=1,
        st_size=len(sample),
    )
    sidecars = set()
    monkeypatch.setattr(offline, "Path", lambda _: SimpleNamespace(lstat=lambda: info))
    monkeypatch.setattr(
        offline,
        "os",
        SimpleNamespace(
            path=SimpleNamespace(
                lexists=lambda candidate: any(candidate.endswith(s) for s in sidecars)
            ),
            O_RDONLY=1,
            O_NOFOLLOW=2,
            O_NONBLOCK=4,
            open=lambda *_: 5,
            fstat=lambda _: info,
            fdopen=lambda *_: SimpleFile(sample),
        ),
    )
    assert offline.main([name]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["watchdog"]["historical_window_passes"]
    assert "historical_window_passes uses the counts in the file" in report["scope"]
    assert "without repeating the comparisons" in report["scope"]

    def unavailable(*_):
        raise OSError("private diagnostic")

    with monkeypatch.context() as patch:
        patch.setattr(offline.os, "open", unavailable)
        assert offline.main([name]) == 2
    with monkeypatch.context() as patch:
        patch.setattr(offline.evidence, "window", unavailable)
        assert offline.main([name]) == 1
    for bad in ("not-a-fixture", "./" + name, "../" + name, "other.sqlite"):
        assert offline.main([bad]) == 2
    for sidecar in ("-wal", "-shm", "-journal"):
        sidecars.add(sidecar)
        assert offline.main([name]) == 2
        sidecars.clear()
    for attr, value in (("st_nlink", 2), ("st_size", 99), ("st_size", 2 * 1024 * 1024 + 1)):
        with monkeypatch.context() as patch:
            patch.setattr(info, attr, value)
            assert offline.main([name]) == 2
    replaced = copy(info)
    replaced.st_ino += 1
    with monkeypatch.context() as patch:
        patch.setattr(offline.os, "fstat", lambda _: replaced)
        assert offline.main([name]) == 2
    with monkeypatch.context() as patch:
        seals = iter((info, replaced))
        patch.setattr(offline, "Path", lambda _: SimpleNamespace(lstat=lambda: next(seals)))
        assert offline.main([name]) == 2
    corrupt = sample[:100] + bytes(len(sample) - 100)
    unrecognized = change(sample, "UPDATE builtin_shadow SET hook='private diagnostic'")
    for prefix in (
        sample[:99],
        sample[:-1],
        b"not a database".ljust(len(sample), b"x"),
        corrupt,
        unrecognized,
    ):
        with monkeypatch.context() as patch:
            patch.setattr(offline.os, "fdopen", lambda *_, data=prefix: SimpleFile(data))
            assert offline.main([name]) == 2
    with monkeypatch.context() as patch:
        patch.delattr(offline.os, "O_NOFOLLOW")
        assert offline.main([name]) == 1
    with monkeypatch.context() as patch:
        patch.setattr(offline, "summarize", lambda _: {"invalid": object()})
        assert offline.main([name]) == 1
    for mode in (stat.S_IFREG | 0o600, stat.S_IFLNK, stat.S_IFIFO):
        info.st_mode = mode
        assert offline.main([name]) == 2
    out = capsys.readouterr()
    assert not out.out and name not in out.err and "not-a-fixture" not in out.err
    assert "private diagnostic" not in out.err
    assert "O_NOFOLLOW" in out.err and out.err.count("Could not produce") == 2


class SimpleFile(io.BytesIO):
    def fileno(self):
        return 5
