"""CL-723: the host watch runs herdr, claude and codex by ONE rule that allows a link and judges its TARGET (`hostpath.check_program_following_links`); the four watchers keep the strict
`hostpath.check_program`. In memory: a fake disk of stat results and links, a fake PATH lookup (no file made, no real herdr, no process); each case well under 50 ms."""

import os
import stat
from pathlib import Path
from typing import Any

import crewhub
import hostpath
import pytest

from test_herdr_program_rule import ME, Disk, install

HOME = "/home/u"


class LinkDisk(Disk):
    """`Disk` with symbolic links: `add_link(path, text, owner)`; `links` holds the link's text (what `readlink` says) and `realpath` resolves by hand, as the real one does."""

    def lstat(self, path: Any) -> os.stat_result:
        where = Path(path)
        path = (
            str(Path(self.realpath(str(where.parent))) / where.name)
            if where.parent != where
            else str(where)
        )  # a folder link on the way is followed, as the system does
        node = self.nodes.get(str(path))
        if node is not None and node[0] == "link":
            return os.stat_result((stat.S_IFLNK | node[1], 0, 0, 1, node[2], 0, 0, 0, 0, 0))
        return super().lstat(path)

    def add_link(self, path: str, text: str, owner: int = ME) -> None:
        self.add(path, "link", 0o777, owner)
        self.links[path] = text

    def realpath(self, path: str) -> str:
        queue = [p for p in Path(path).parts[1:]]
        here = Path("/")
        for _ in range(100):
            if not queue:
                return str(here)
            part = queue.pop(0)
            if part == "..":
                here = here.parent
                continue
            step = here / part
            if str(step) in self.links:
                text = self.links[str(step)]
                if text.startswith("/"):
                    here = Path("/")
                queue = [p for p in Path(text).parts if p != "/"] + queue
                continue
            here = step
        raise OSError("too many links")


def native_claude_disk() -> LinkDisk:
    """The native installer: `~/.local/bin/claude` -> `~/.local/share/claude/versions/2.1.325`, every folder the user's and 755."""
    disk = LinkDisk()
    for folder in ("/", "/home"):
        disk.add(folder, "dir", 0o755, 0)
    for folder in (
        HOME,
        f"{HOME}/.local",
        f"{HOME}/.local/bin",
        f"{HOME}/.local/share",
        f"{HOME}/.local/share/claude",
        f"{HOME}/.local/share/claude/versions",
    ):
        disk.add(folder, "dir", 0o755, ME)
    disk.add(f"{HOME}/.local/share/claude/versions/2.1.325", "file", 0o755, ME)
    disk.add_link(f"{HOME}/.local/bin/claude", f"{HOME}/.local/share/claude/versions/2.1.325")
    return disk


def test_a_link_to_a_good_target_is_run_as_its_target(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, native_claude_disk())
    assert (
        hostpath.check_program_following_links(f"{HOME}/.local/bin/claude")
        == f"{HOME}/.local/share/claude/versions/2.1.325"
    )


def test_a_target_someone_else_can_write_is_refused_naming_the_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = native_claude_disk()
    disk.add(f"{HOME}/.local/share/claude/versions/2.1.325", "file", 0o775, ME)
    install(monkeypatch, disk)
    with pytest.raises(hostpath.Refused) as caught:
        hostpath.check_program_following_links(f"{HOME}/.local/bin/claude")
    assert "2.1.325 is writable by group or others" in str(caught.value)
    assert "no link into one" in str(caught.value)  # the advice


def test_a_target_owned_by_somebody_else_or_not_executable_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for mode, uid, word in (
        (0o755, 4242, "belongs to somebody else"),
        (0o644, ME, "not executable"),
    ):
        disk = native_claude_disk()
        disk.add(f"{HOME}/.local/share/claude/versions/2.1.325", "file", mode, uid)
        install(monkeypatch, disk)
        with pytest.raises(hostpath.Refused, match=word):
            hostpath.check_program_following_links(f"{HOME}/.local/bin/claude")


def test_a_link_in_a_world_writable_folder_or_owned_by_somebody_else_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = native_claude_disk()
    disk.add(f"{HOME}/.local/bin", "dir", 0o777, ME)  # the folder that holds the link
    install(monkeypatch, disk)
    with pytest.raises(hostpath.Refused, match="fails the route rule"):
        hostpath.check_program_following_links(f"{HOME}/.local/bin/claude")
    disk = native_claude_disk()
    disk.add_link(
        f"{HOME}/.local/bin/claude", f"{HOME}/.local/share/claude/versions/2.1.325", owner=4242
    )
    install(monkeypatch, disk)
    with pytest.raises(hostpath.Refused, match="belongs to somebody else"):
        hostpath.check_program_following_links(f"{HOME}/.local/bin/claude")


def npm_disk() -> LinkDisk:
    """npm's prefix: `<prefix>/bin/claude` -> `../lib/node_modules/pkg/cli.js` (relative), and a second link in a chain."""
    disk = LinkDisk()
    for folder in ("/", "/home"):
        disk.add(folder, "dir", 0o755, 0)
    for folder in (
        HOME,
        f"{HOME}/n",
        f"{HOME}/n/bin",
        f"{HOME}/n/lib",
        f"{HOME}/n/lib/node_modules",
        f"{HOME}/n/lib/node_modules/pkg",
        f"{HOME}/other",
    ):
        disk.add(folder, "dir", 0o755, ME)
    disk.add(f"{HOME}/n/lib/node_modules/pkg/cli.js", "file", 0o755, ME)
    disk.add_link(f"{HOME}/n/bin/claude", "../lib/node_modules/pkg/cli.js")
    return disk


def test_a_relative_link_is_followed_and_a_chain_is_walked_hop_by_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = npm_disk()
    install(monkeypatch, disk)
    assert (
        hostpath.check_program_following_links(f"{HOME}/n/bin/claude")
        == f"{HOME}/n/lib/node_modules/pkg/cli.js"
    )
    disk.add_link(
        f"{HOME}/other/claude", f"{HOME}/n/bin/claude"
    )  # a chain: other/claude -> n/bin/claude -> the script
    install(monkeypatch, disk)
    assert (
        hostpath.check_program_following_links(f"{HOME}/other/claude")
        == f"{HOME}/n/lib/node_modules/pkg/cli.js"
    )
    disk.add(
        f"{HOME}/n/bin", "dir", 0o777, ME
    )  # the MIDDLE hop's folder is writable by others: the chain is refused though the first folder is clean
    install(monkeypatch, disk)
    with pytest.raises(hostpath.Refused, match="fails the route rule"):
        hostpath.check_program_following_links(f"{HOME}/other/claude")


def test_a_link_text_with_a_dotdot_after_a_name_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    disk = npm_disk()
    disk.add_link(f"{HOME}/n/bin/claude", "../lib/x/../node_modules/pkg/cli.js")
    install(monkeypatch, disk)
    with pytest.raises(hostpath.Refused, match="not a plain path"):
        hostpath.check_program_following_links(f"{HOME}/n/bin/claude")


def mise_disk(shim_folder: str = f"{HOME}/.local/share/mise/shims") -> LinkDisk:
    disk = LinkDisk()
    for folder in ("/", "/usr", "/usr/bin", "/home"):
        disk.add(folder, "dir", 0o755, 0)
    for folder in (
        HOME,
        f"{HOME}/.local",
        f"{HOME}/.local/share",
        f"{HOME}/.local/share/mise",
        shim_folder,
    ):
        disk.add(folder, "dir", 0o755, ME)
    disk.add("/usr/bin/mise", "file", 0o755, 0)
    disk.add_link(f"{shim_folder}/claude", "/usr/bin/mise")
    return disk


def test_a_mise_shim_is_run_as_the_shim_and_a_mise_link_elsewhere_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(monkeypatch, mise_disk())
    shim = f"{HOME}/.local/share/mise/shims/claude"
    assert (
        hostpath.check_program_following_links(shim) == shim
    )  # the target (mise, root's) was judged; the shim is what runs
    install(
        monkeypatch, mise_disk(shim_folder=f"{HOME}/.local/share/mise/bin")
    )  # not a `shims` folder: it cannot be told which program this stands for
    with pytest.raises(hostpath.Refused, match="outside mise's shims folder"):
        hostpath.check_program_following_links(f"{HOME}/.local/share/mise/bin/claude")


def test_a_program_that_is_not_there_is_refused_with_its_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    disk = native_claude_disk()
    del disk.nodes[f"{HOME}/.local/share/claude/versions/2.1.325"]  # a stale link
    install(monkeypatch, disk)
    with pytest.raises(hostpath.Refused, match="cannot be looked at"):
        hostpath.check_program_following_links(f"{HOME}/.local/bin/claude")


def test_the_four_strict_watchers_still_refuse_a_link(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, native_claude_disk())
    with pytest.raises(hostpath.Refused, match="is, or goes through, a link"):
        hostpath.check_program(f"{HOME}/.local/bin/claude")


def test_the_host_watch_judges_herdr_once_and_ends_with_exit_3_or_runs_what_it_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(crewhub, "HERDR_CHECKED", [])
    monkeypatch.setattr(crewhub, "HOST_WATCH_RULE", [True])
    monkeypatch.setattr(crewhub, "PROGRAM_REFUSED", {})
    monkeypatch.setattr(crewhub, "_program_entry", lambda name: ("/found", f"/found/{name}"))
    monkeypatch.setattr(
        crewhub.hostpath, "check_program_following_links", lambda path: f"{path}-target"
    )
    assert crewhub.check_host_herdr_program() == "/found/herdr-target"
    assert crewhub.herdr_program() == "/found/herdr-target"  # every call runs what was judged
    monkeypatch.setattr(crewhub, "HERDR_CHECKED", [])

    def refuse(path: str) -> str:
        raise hostpath.Refused(f"{path} is writable by group or others")

    monkeypatch.setattr(crewhub.hostpath, "check_program_following_links", refuse)
    with pytest.raises(crewhub.CliError) as caught:
        crewhub.check_host_herdr_program()
    assert (
        caught.value.code == crewhub.EXIT_AUTH
        and "herdr is not run: /found/herdr is writable" in str(caught.value)
    )
    assert crewhub.HERDR_CHECKED == []  # no bare word, nothing pinned
    monkeypatch.setattr(crewhub, "_program_entry", lambda name: None)
    with pytest.raises(crewhub.CliError, match="not on the PATH") as missing:
        crewhub.check_host_herdr_program()
    assert missing.value.code == crewhub.EXIT_AUTH


def test_a_refused_claude_ends_that_lane_start_with_the_sentence_and_the_rule_is_off_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(crewhub, "PROGRAM_REFUSED", {})
    monkeypatch.setattr(crewhub, "_program_entry", lambda name: ("/found", f"/found/{name}"))

    def refuse(path: str) -> str:
        raise hostpath.Refused(
            f"{path} is writable by group or others. Install it where only you or root can write it"
        )

    monkeypatch.setattr(crewhub.hostpath, "check_program_following_links", refuse)
    monkeypatch.setattr(
        crewhub, "HOST_WATCH_RULE", []
    )  # an ordinary command: as found, the rule is never asked
    assert crewhub.host_program("claude") == "/found/claude"
    monkeypatch.setattr(crewhub, "HOST_WATCH_RULE", [True])
    look = crewhub._look_program("claude")
    assert look.answer == "no_program" and look.detail.startswith(
        "claude is not run: /found/claude is writable by group or others"
    )
    assert (
        crewhub.PROGRAM_REFUSED["claude"] == look.detail
    )  # what the lane start says in place of "the doctor says why"
    assert crewhub._look_login("claude").answer == "no_program"
    assert (
        crewhub.host_program("codex") is None and "codex" in crewhub.PROGRAM_REFUSED
    )  # codex is judged on its own; no fall-back to another hit


def test_a_lane_runs_the_judged_folders_entry_even_when_the_panes_own_path_would_pick_another_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-723 round 1 (the reviewer's case): the watch's PATH finds a safe claude; the pane's PATH would find another copy in a folder others can write. Herdr is told only the KIND, so the judged
    folder goes FIRST on the pane's PATH, every time, and a program the rule refuses is a refusal."""
    monkeypatch.setattr(crewhub, "HOST_WATCH_RULE", [True])
    monkeypatch.setattr(crewhub, "PROGRAM_REFUSED", {})
    monkeypatch.setattr(crewhub, "PROGRAM_FOLDER", {})
    monkeypatch.setattr(
        crewhub, "_program_entry", lambda name: (f"{HOME}/.local/bin", f"{HOME}/.local/bin/{name}")
    )
    monkeypatch.setattr(
        crewhub.shutil, "which", lambda name: f"/tmp/writable/{name}"
    )  # the pane's lookup finds ANOTHER copy; today that makes the prefix empty
    monkeypatch.setattr(
        crewhub.hostpath,
        "check_program_following_links",
        lambda path: f"{HOME}/.local/share/claude/versions/2.1.325",
    )
    dirs = crewhub.agent_path_prefix("claude")
    assert dirs[0] == f"{HOME}/.local/bin"  # the folder the judged entry was found in is first
    assert crewhub.path_export_line(dirs).startswith(f"export PATH={HOME}/.local/bin:")
    monkeypatch.setattr(
        crewhub, "HOST_WATCH_RULE", []
    )  # outside the host watch: as before, the pane's own lookup stands
    assert crewhub.agent_path_prefix("claude") == []
    monkeypatch.setattr(crewhub, "HOST_WATCH_RULE", [True])

    def refuse(path: str) -> str:
        raise hostpath.Refused(f"{path} is writable by group or others")

    monkeypatch.setattr(crewhub.hostpath, "check_program_following_links", refuse)
    with pytest.raises(crewhub.Answer) as caught:
        crewhub.agent_path_prefix("claude")
    assert caught.value.word == "no_program" and "claude is not run" in caught.value.detail


def test_a_folder_that_is_a_link_is_walked_to_what_it_leads_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A directory link on the way (`/bin -> usr/bin`): the folders it leads through are judged, so a writable `/usr/bin` behind it is refused."""
    disk = LinkDisk()
    for folder in ("/", "/usr", "/usr/bin"):
        disk.add(folder, "dir", 0o755, 0)
    disk.add("/usr/bin/herdr", "file", 0o755, 0)
    disk.add_link("/bin", "usr/bin", owner=0)
    install(monkeypatch, disk)
    assert hostpath.check_program_following_links("/bin/herdr") == "/usr/bin/herdr"
    disk.add("/usr/bin", "dir", 0o777, 0)
    install(monkeypatch, disk)
    with pytest.raises(hostpath.Refused, match="fails the route rule"):
        hostpath.check_program_following_links("/bin/herdr")
