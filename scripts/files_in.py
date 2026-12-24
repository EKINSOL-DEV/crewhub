"""The files a check reads. A check that looks through a folder and finds nothing there proves
nothing: it stays green after the folder was moved. `files_in` refuses that."""

from pathlib import Path


def files_in(folder: Path, pattern: str = "**/*.py") -> list[Path]:
    """The files of `folder` that fit the pattern, sorted; an error when there is none."""
    found = sorted(path for path in folder.glob(pattern) if path.is_file())
    if not found:
        raise FileNotFoundError(f"no {pattern} in {folder}: this check would look at nothing")
    return found
