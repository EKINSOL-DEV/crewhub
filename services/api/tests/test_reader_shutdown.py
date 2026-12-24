"""Visibility of viewer hits at risk when shutdown cannot run the final flush."""

import logging

import pytest

from crewhub_loops.domain import reader_log


def test_shutdown_warns_only_for_pending_hits_without_exposing_viewer_data(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(reader_log, "_counts", {})
    reader_log.warn_unflushed()
    assert not caplog.records

    pending: dict[tuple[str, str, str, str, int, str], list[object]] = {
        ("one", "first", "GET", "route", 200, "minute"): [5, "project"],
        ("two", "second", "GET", "route", 403, "minute"): [2, None],
    }
    monkeypatch.setattr(reader_log, "_counts", pending)
    reader_log.warn_unflushed()
    assert caplog.record_tuples == [
        (
            reader_log.log.name,
            logging.WARNING,
            "Shutdown could not confirm the final read log write (7 reads)",
        )
    ]
    assert [entry[0] for entry in pending.values()] == [5, 2]
