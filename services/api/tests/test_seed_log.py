"""CL-450: a start-up seed that fails logs the class of the error, never the text of it (a YAML error quotes the offending line of the file)."""

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.main import seed_on_startup


def test_a_bad_features_file_logs_the_class_and_not_the_line_it_quotes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "seed").mkdir()
    (tmp_path / "seed" / "features.yaml").write_text("key: [synthetic-value-xyz\n")
    state: Any = SimpleNamespace(settings=SimpleNamespace(config_dir=tmp_path), db=None, bus=None)
    with caplog.at_level(logging.ERROR):
        seed_on_startup(state)  # a bad file never stops boot
    assert "feature seed skipped: " in caplog.text and "Error" in caplog.text.split("skipped: ")[1]
    assert "synthetic-value-xyz" not in caplog.text
