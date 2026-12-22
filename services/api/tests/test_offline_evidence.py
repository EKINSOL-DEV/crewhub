"""Small synthetic snapshots. No database or fixture is opened on disk."""

import io
import json
import sqlite3
import stat
import sys
from contextlib import closing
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


def test_example_separates_historical_coverage_from_drain_and_differences(capsys):
    assert offline.main(["--example"]) == 0
    report = json.loads(capsys.readouterr().out)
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
    assert not report["release_report"]["drain_confirmed"]
    tainted = change(
        sample,
        """
        INSERT INTO builtin_shadow_taints VALUES (1,'watchdog-nudge');
        INSERT INTO builtin_shadow_taints VALUES (2,'release-report');
    """,
    )
    report = offline.summarize(tainted)
    assert not report["watchdog"]["historical_window_passes"]
    assert report["watchdog"]["taints"] == 1
    assert not report["release_report"]["drain_confirmed"]
    empty = change(sample, "DELETE FROM builtin_shadow; DELETE FROM builtin_shadow_boots;")
    report = offline.summarize(empty)
    assert not report["watchdog"]["has_run"]
    assert report["watchdog"]["covered"] == 0 and report["release_report"] is None


def test_partial_window_preserves_reasons_and_aggregate_planned_coverage(sample):
    data = change(
        sample,
        """
        DELETE FROM builtin_shadow WHERE kind IN ('nudge','planned_early_agent','planned_early_coord');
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
        "UPDATE builtin_shadow SET outcome='unrecognized'",
        "UPDATE builtin_shadow SET kind='unrecognized'",
        "UPDATE builtin_shadow SET boot_id=1 WHERE boot_id=2",
        "INSERT INTO builtin_shadow_taints VALUES (3,'watchdog-nudge')",
    ):
        with pytest.raises(ValueError):
            offline.summarize(change(sample, sql))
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
    assert json.loads(capsys.readouterr().out)["watchdog"]["historical_window_passes"]
    for bad in ("not-a-fixture", "./" + name, "../" + name, "other.sqlite"):
        assert offline.main([bad]) == 2
    for sidecar in ("-wal", "-shm", "-journal"):
        sidecars.add(sidecar)
        assert offline.main([name]) == 2
        sidecars.clear()
    for mode in (stat.S_IFREG | 0o600, stat.S_IFLNK, stat.S_IFIFO):
        info.st_mode = mode
        assert offline.main([name]) == 2
    out = capsys.readouterr()
    assert not out.out and name not in out.err and "not-a-fixture" not in out.err


class SimpleFile(io.BytesIO):
    def fileno(self):
        return 5
