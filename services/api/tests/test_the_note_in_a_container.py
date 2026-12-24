"""CL-962: with Docker the note that crewhub ran here stands in a small volume of its own, apart from the data, and only where the
guide's own overlay is used."""

import re
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]


def api(name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    whole = yaml.safe_load((ROOT / name).read_text())
    return whole["services"]["api"], whole.get("volumes") or {}


def test_the_note_is_in_its_own_volume_that_the_server_may_write() -> None:
    local, volumes = api("compose.local.yaml")
    folder = str(PurePosixPath(local["environment"]["CHL_HAS_RUN_FILE"]).parent)
    mounts = {m["target"]: (m["type"], m["source"]) for m in local["volumes"]}
    assert mounts[folder] == ("volume", "chl-known") and "chl-known" in volumes
    assert sum(source == "chl-known" for _, source in mounts.values()) == 1
    # a new volume takes the owner of the folder in the image, and the server is not root
    made = re.findall(
        r"^RUN mkdir -p (.*) && chown -R crewhub:crewhub (.*)$",
        (ROOT / "infra" / "api.Dockerfile").read_text(),
        re.M,
    )
    assert len(made) == 1 and all(folder in part.split() for part in made[0])


def test_the_base_file_which_other_installations_share_has_no_note() -> None:
    base, volumes = api("compose.yaml")
    assert "CHL_HAS_RUN_FILE" not in base["environment"] and "chl-known" not in volumes
