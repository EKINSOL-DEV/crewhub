"""`GET /api/skills/{name}` (K): the crewhub-lead skill text with its version (PLAN-agents §4.7).

The text lives in `skills/<name>/`: `SKILL.md` and a `skill.json` manifest (name, version, files,
sha256). A person bumps the version with any text change; the manifest hash makes a change without a
bump loud (the route refuses to serve a directory whose files no longer match its manifest).
`?version=N` pins: a version other than the served one is 409 `skill_version_mismatch`, never a
silent fallback. A running action keeps the policy version it started with because the server
only ever serves the deployed text.
"""

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import require_user

MOUNT_ORDER = 650  # CL-592.1: where create_app mounts this router (today's order)
router = APIRouter(prefix="/api")

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*\Z")
MAX_FILE_BYTES = 256 * 1024


def skills_dir() -> Path:
    configured = os.environ.get("CHL_SKILLS_DIR")
    if configured:
        return Path(configured)
    image = Path("/app/skills")
    return image if image.is_dir() else Path(__file__).resolve().parents[6] / "skills"


def skill_hash(files: dict[str, bytes]) -> str:
    """sha256 over the files in path order; clients/crewhub_skill.py computes the same value."""
    digest = hashlib.sha256()
    for path, data in sorted(files.items()):
        digest.update(path.encode() + b"\0" + str(len(data)).encode() + b"\0" + data)
    return digest.hexdigest()


def load(name: str) -> dict[str, object]:
    if not NAME.fullmatch(name):
        raise ApiError("not_found", "Unknown skill")
    root = (skills_dir() / name).resolve()
    if root.parent != skills_dir().resolve() or not root.is_dir():
        raise ApiError("not_found", "Unknown skill")
    try:
        manifest = json.loads((root / "skill.json").read_text())
        listed = manifest["files"]
        version = manifest["version"]
        expected = manifest["sha256"]
        if (
            manifest["name"] != name
            or not isinstance(version, int)
            or isinstance(version, bool)
            or version < 1
            or not isinstance(listed, list)
            or not listed
        ):
            raise ValueError
        files: dict[str, bytes] = {}
        for path in listed:
            if not isinstance(path, str) or not FILE.fullmatch(path) or path in files:
                raise ValueError
            target = (root / path).resolve()
            if root not in target.parents or not target.is_file():
                raise ValueError
            data = target.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                raise ValueError
            data.decode("utf-8")
            files[path] = data
    except (OSError, ValueError, KeyError, TypeError):
        raise ApiError("internal_error", "The skill files are not served") from None
    digest = skill_hash(files)
    if digest != expected:
        raise ApiError("internal_error", "The skill text does not match its manifest")
    return {
        "name": name,
        "version": version,
        "sha256": digest,
        "files": [{"path": p, "content": files[p].decode("utf-8")} for p in sorted(files)],
    }


@router.get("/skills/{name}", dependencies=[Depends(require_user)])
def get_skill(
    name: str,
    request: Request,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    skill = load(name)
    if version is not None and version != skill["version"]:
        raise ApiError(
            "skill_version_mismatch",
            "This server serves another version of the skill",
            {"served": skill["version"], "requested": version},
        )
    etag = f'"{skill["version"]}-{skill["sha256"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(skill, headers={"ETag": etag})
