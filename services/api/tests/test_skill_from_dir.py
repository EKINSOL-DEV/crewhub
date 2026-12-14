"""`crewhub skill install --from-dir` (CL-270): the installer reads the lead skill from the release on disk.

No agent name, no key file, no API: the Api class is made to fail if it is built and every `os.open` is
recorded. The files installed equal the source; a changed file (sha256 mismatch) and a manifest path
outside the skill directory are refused.
"""

import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

CLIENTS = Path(__file__).resolve().parents[3] / "clients"


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, CLIENTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def release_skill(root: Path, text: str = "# the lead skill\n") -> Path:
    """`<root>/crewhub-lead/{skill.json,SKILL.md}` with the manifest hash the server computes."""
    skill = root / "crewhub-lead"
    skill.mkdir(parents=True)
    data = text.encode()
    digest = hashlib.sha256(b"SKILL.md\0" + str(len(data)).encode() + b"\0" + data).hexdigest()
    (skill / "SKILL.md").write_bytes(data)
    (skill / "skill.json").write_text(
        json.dumps({"name": "crewhub-lead", "version": 6, "files": ["SKILL.md"], "sha256": digest})
    )
    return root


def run(crewhub: ModuleType, skills: Path, dest: Path) -> int:
    argv = ["skill", "install", "crewhub-lead", "--from-dir", str(skills)]
    return int(crewhub.main([*argv, "--target", "claude", "--dest", str(dest)]))


def test_the_skill_installs_from_the_release_without_an_agent_a_key_or_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crewhub = load("crewhub")
    skills = release_skill(tmp_path / "release" / "skills")
    dest = tmp_path / "work" / ".claude" / "skills"
    dest.mkdir(parents=True, mode=0o700)
    for var in ("CREWHUB_AGENT", "CREWHUB_SECRETS_DIR", "CREWHUB_SOCKET"):
        monkeypatch.delenv(var, raising=False)

    def no_api(*_: object, **__: object) -> None:
        raise AssertionError("the API client was built: --from-dir must be offline")

    monkeypatch.setattr(crewhub, "Api", no_api)
    opened: list[str] = []
    real_open = os.open

    def recording_open(path: str | bytes | os.PathLike[str], *args: object, **kw: object) -> int:
        opened.append(os.fsdecode(path))
        return real_open(path, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", recording_open)

    assert run(crewhub, skills, dest) == 0
    monkeypatch.undo()

    assert (dest / "crewhub-lead" / "SKILL.md").read_bytes() == b"# the lead skill\n"
    assert opened, "the recording saw nothing"
    assert not [p for p in opened if p.endswith(".key") or "secrets" in p], opened


def test_a_changed_file_and_a_path_outside_the_skill_are_refused(tmp_path: Path) -> None:
    skill_mod = load("crewhub_skill")
    skills = release_skill(tmp_path / "skills")
    (skills / "crewhub-lead" / "SKILL.md").write_text("# changed after the manifest\n")
    dest = tmp_path / "dest"
    dest.mkdir(mode=0o700)
    request = skill_mod.dir_request(str(skills))
    with pytest.raises(skill_mod.SkillError, match="sha256"):
        skill_mod.install(request, "crewhub-lead", "claude", str(dest))
    assert not list(dest.iterdir())

    manifest = skills / "crewhub-lead" / "skill.json"
    body = json.loads(manifest.read_text())
    body["files"] = ["../SKILL.md"]
    manifest.write_text(json.dumps(body))
    with pytest.raises(skill_mod.SkillError, match="outside the skill"):
        skill_mod.install(request, "crewhub-lead", "claude", str(dest))


def test_a_link_in_the_release_is_not_followed(tmp_path: Path) -> None:
    skill_mod = load("crewhub_skill")
    skills = release_skill(tmp_path / "skills")
    target = tmp_path / "elsewhere.md"
    target.write_text("# not the skill\n")
    (skills / "crewhub-lead" / "SKILL.md").unlink()
    (skills / "crewhub-lead" / "SKILL.md").symlink_to(target)
    dest = tmp_path / "dest"
    dest.mkdir(mode=0o700)
    with pytest.raises(skill_mod.SkillError, match="plain file"):
        skill_mod.install(skill_mod.dir_request(str(skills)), "crewhub-lead", "claude", str(dest))


@pytest.mark.parametrize("what", ["payload", "manifest", "directory"])
def test_a_file_or_directory_others_can_write_is_refused_and_nothing_is_installed(
    tmp_path: Path, what: str
) -> None:
    """The rule `trusted_file` applies to the script: no write bit for group or others, on the opened file."""
    skill_mod = load("crewhub_skill")
    skills = release_skill(tmp_path / "skills")
    skill = skills / "crewhub-lead"
    nested = skill / "extra"
    if (
        what == "directory"
    ):  # a manifest naming a file in a group-writable directory between DIR and the file
        nested.mkdir()
        (nested / "more.md").write_text("more\n")
        body = json.loads((skill / "skill.json").read_text())
        data = {"SKILL.md": (skill / "SKILL.md").read_bytes(), "extra/more.md": b"more\n"}
        digest = skill_mod.skill_hash(data)
        body.update(files=["SKILL.md", "extra/more.md"], sha256=digest)
        (skill / "skill.json").write_text(json.dumps(body))
        nested.chmod(0o775)
    else:
        target = skill / ("SKILL.md" if what == "payload" else "skill.json")
        target.chmod(0o666)
    dest = tmp_path / "dest"
    dest.mkdir(mode=0o700)
    with pytest.raises(skill_mod.SkillError):
        skill_mod.install(skill_mod.dir_request(str(skills)), "crewhub-lead", "claude", str(dest))
    assert not list(dest.iterdir())


def test_a_folder_of_that_name_without_our_marker_is_refused_and_one_with_it_is_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-271: both roads end in `install`; the offline one is run here. Something unrelated of that name is never overwritten."""
    crewhub = load("crewhub")
    skills = release_skill(tmp_path / "release" / "skills")
    dest = tmp_path / "work" / "skills"
    dest.mkdir(parents=True, mode=0o700)
    (dest / "crewhub-lead").mkdir(mode=0o700)
    (dest / "crewhub-lead" / "mine.txt").write_text("not a crewhub skill")
    assert run(crewhub, skills, dest) != 0
    assert "not a skill that crewhub installed" in capsys.readouterr().err
    assert [p.name for p in (dest / "crewhub-lead").iterdir()] == ["mine.txt"]  # untouched
    (dest / "crewhub-lead" / "mine.txt").unlink()
    (dest / "crewhub-lead").rmdir()
    assert run(crewhub, skills, dest) == 0  # nothing there: installed, with its marker
    (dest / "crewhub-lead" / "SKILL.md").write_text("an owner's edit\n")
    assert (
        run(crewhub, skills, dest) == 0
        and (dest / "crewhub-lead" / "SKILL.md").read_bytes() == b"# the lead skill\n"
    )
