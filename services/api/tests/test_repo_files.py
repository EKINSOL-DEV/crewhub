from pathlib import Path

import pytest

from repo_files import files_in


def test_a_look_through_a_folder_without_files_is_refused(tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    for folder in (tmp_path / "empty", tmp_path / "moved"):
        with pytest.raises(FileNotFoundError, match="would look at nothing"):
            files_in(folder)
    (tmp_path / "empty" / "a.py").touch()
    assert files_in(tmp_path) == [tmp_path / "empty" / "a.py"]
