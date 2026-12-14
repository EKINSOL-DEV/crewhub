"""CL-728: a unit file under infra/ whose ExecStart starts a program by a path under the home must start a program that
the repository itself provides. A stale one is a timer that fails on every tick for a person (`infra/user/crewhub-doctor.service`
started `~/.local/bin/crewhub-loops doctor`, a command that only says "retired", for six weeks after its install step was gone).

Read from the repository's own files, no list kept by hand:
- `%h/.local/bin/NAME`: `scripts/wrappers/NAME` must exist (the wrappers the installs copy); a wrapper of the host CLI
  (`clients/crewhub_host.py`) must not be asked for a subcommand that CLI retired (its own RETIRED_COMMANDS).
- `%h/.local/share/crewhub-loops/current/REL` (the service's release pointer) and `%h/Work/crewhub-loops[-deploy]/REL` (a checkout):
  REL must be a file of the repository.
Any other shape under the home is NOT decided here (the test cannot know what an operator placed); the PR body lists them."""

import re
from pathlib import Path

from public_copy import IS_PRIVATE_COPY, private_path

ROOT = Path(__file__).resolve().parents[3]
INFRA = ROOT / "infra"
RELEASE = "%h/.local/share/crewhub-loops/current/"
CHECKOUT = re.compile(r"%h/Work/crewhub-loops(?:-deploy)?/(.+)")
EXEC = re.compile(r"^ExecStart=[-@:+!]*(.+)$", re.M)


def retired_subcommands(root: Path = ROOT) -> set[str]:
    text = (root / "clients/crewhub_host.py").read_text()
    found = re.search(r"^RETIRED_COMMANDS = \(([^)]*)\)", text, re.M)
    assert found, (
        "clients/crewhub_host.py no longer has a RETIRED_COMMANDS tuple: this test reads it"
    )
    return set(re.findall(r'"([^"]+)"', found.group(1)))


def stale_programs(units: dict[str, str], root: Path = ROOT) -> list[str]:
    """One sentence per unit whose home-path program the repository does not provide; an empty list when all are provided."""
    retired = retired_subcommands(root)
    out: list[str] = []
    for name, text in sorted(units.items()):
        for line in EXEC.findall(text):
            words = line.split()
            at = next((i for i, w in enumerate(words) if w.startswith("%h/")), None)
            if at is None:
                continue
            program, rest = words[at], words[at + 1 :]
            if program.startswith("%h/.local/bin/"):
                wrapper = root / "scripts/wrappers" / program.rsplit("/", 1)[1]
                if not wrapper.is_file():
                    out.append(f"{name}: {program} is not a wrapper of scripts/wrappers/")
                elif "crewhub_host.py" in wrapper.read_text() and rest and rest[0] in retired:
                    out.append(
                        f"{name}: `{program} {rest[0]}` is a subcommand the host CLI retired"
                    )
            elif program.startswith(RELEASE) or CHECKOUT.fullmatch(program):
                rel = (
                    program.removeprefix(RELEASE)
                    if program.startswith(RELEASE)
                    else CHECKOUT.fullmatch(program).group(1)
                )
                if not (root / rel).is_file():
                    out.append(
                        f"{name}: {program} names {rel}, which is not a file of the repository"
                    )
    return out


def test_every_unit_under_infra_starts_a_program_the_repository_provides():
    units = {}
    for path in sorted(INFRA.rglob("*.service")):
        name = path.relative_to(ROOT).as_posix()
        if name.startswith("infra/user/"):
            path = private_path(name)
        units[name] = path.read_text()
    if IS_PRIVATE_COPY:
        assert len(units) > 10, "the unit files under infra/ were not found"
    else:
        assert len(units) == 9, "expected nine public unit files under infra/"
    assert stale_programs(units) == []
