"""CL-588 (in memory: a fake screen, a fake herdr; no claude, no herdr, no process): claude's newer folder-trust dialog has `Yes, I trust this folder` PRESELECTED (the text is the one seen on
the owner's webby start, 1/11). The trust step answers it with ONE Enter, and only for exactly the root the server vouches for; a dialog with neither answer selected, or for another folder, is refused
(Escape). And a start that is not ready where no trust step may answer is `start_unproven` with the waiting question's first line, never `no_herdr` while herdr answered."""

from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from test_lane_runner import REAL_DIALOG, _compiled, lane  # noqa: F401  (module fixtures there)
from test_start_by_pane import refusal
from test_start_proof import Harness

ROOT = "/home/user/Work/acme-website"
YES_PRESELECTED = (
    "Accessing workspace:\n"
    f"{ROOT}\n\n"
    "Quick safety check: Is this a project you created or one you trust? (Like your own code, a well-known open source project, or work from your team).\n"
    "If not, take a moment to review what's in this folder first.\n\n"
    "Claude Code'll be able to read, edit, and execute files here.\n\n"
    "Security guide\n\n"
    "  No, exit\n"
    "❯ Yes, I trust this folder\n\n"
    "Enter to confirm · Esc to cancel"
)


@pytest.mark.usefixtures("private_home")  # CL-836: the lead's folder is the home, which must exist
def test_the_yes_preselected_dialog_is_answered_by_one_enter_for_the_vouched_root_only_and_a_not_ready_start_is_not_no_herdr(
    lane: ModuleType,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys: list[str] = []

    def run(
        screen: str, root: str | None = ROOT, *, second: str | None = None, blocked: bool = True
    ) -> str:
        keys.clear()
        shown = iter([screen, second or screen])
        return lane.answer_trust(
            lambda: next(shown),
            keys.append,
            lambda _s: None,
            lambda: "blocked" if blocked else "working",
            waits=2,
            root=root,
        )

    # the exact dialog of the 1/11 start, herdr says blocked, the path is the vouched root: Enter only (no Down), after ONE re-read that shows the same
    assert run(YES_PRESELECTED) == "answered" and keys == ["Enter"]
    # for another folder, or when no root is vouched for: refused with Escape, never Enter
    assert run(YES_PRESELECTED, "/home/user/Work/other") == "folder_untrusted" and keys == [
        "Escape"
    ]
    assert run(YES_PRESELECTED, None) == "folder_untrusted" and keys == ["Escape"]
    assert run(YES_PRESELECTED.replace(ROOT, ROOT + "/sub")) == "folder_untrusted" and keys == [
        "Escape"
    ]
    # herdr does not say blocked (a paste in the input box copies every line): nothing is pressed at all
    assert run(YES_PRESELECTED, blocked=False) == "folder_untrusted" and keys == []
    # neither answer is selected: refused; the screen changes between the two reads (the arrow moved away): refused
    neither = YES_PRESELECTED.replace("❯ Yes", "  Yes")
    assert run(neither) == "folder_untrusted" and keys == ["Escape"]
    assert run(YES_PRESELECTED, second=neither) == "folder_untrusted" and keys == ["Escape"]
    # the older dialog (No preselected, one Down) keeps working
    before, after = (
        REAL_DIALOG.format(no="❯ No, exit", yes="  Yes, I trust this folder"),
        REAL_DIALOG.format(no="  No, exit", yes="❯ Yes, I trust this folder"),
    )
    assert run(before, "/home/user/Work/cw", second=after) == "answered" and keys == [
        "Down",
        "Enter",
    ]
    # the path must be exact: a path that WRAPPED onto a second line (the first line equals the root, another folder is meant) and a no-break space inside a name are refused
    wrapped = YES_PRESELECTED.replace(ROOT + "\n", ROOT + "\n/private\n")
    assert run(wrapped) == "folder_untrusted" and keys == ["Escape"]
    # nothing trailing and nothing skipped: a trailing space or no-break space, and a line of no-break spaces (a wrapped continuation) between the path and the heading, are refused
    assert run(
        YES_PRESELECTED.replace(ROOT + "\n", ROOT + " \n")
    ) == "folder_untrusted" and keys == ["Escape"]
    assert run(
        YES_PRESELECTED.replace(ROOT + "\n", ROOT + "\u00a0\n")
    ) == "folder_untrusted" and keys == ["Escape"]
    assert run(
        YES_PRESELECTED.replace(ROOT + "\n\n", ROOT + "\n\u00a0\n")
    ) == "folder_untrusted" and keys == ["Escape"]
    # the block must be the ACTIVE dialog's: two blocks, an earlier block in front of a dialog for another folder, and an earlier block in front of a dialog without its own: all refused
    other = YES_PRESELECTED.replace(ROOT, "/home/user/Work/other")
    earlier = "Accessing workspace:\n" + ROOT + "\n\nQuick safety check: an earlier line\n\n"
    assert run(earlier + other) == "folder_untrusted" and keys == ["Escape"]
    assert run(earlier + YES_PRESELECTED.split("\n\n", 1)[1]) == "folder_untrusted" and keys == [
        "Escape"
    ]
    two = YES_PRESELECTED.replace(
        "Security guide", "Accessing workspace:\n/home/user/Work/other\nSecurity guide"
    )
    assert run(two) == "folder_untrusted" and keys == ["Escape"]  # one dialog, two path blocks
    assert run(YES_PRESELECTED + "\n" + YES_PRESELECTED) == "folder_untrusted" and keys == [
        "Escape"
    ]
    spaced = "/home/user/Work/my project"
    assert run(
        YES_PRESELECTED.replace(ROOT, spaced.replace(" ", "\u00a0")), spaced
    ) == "folder_untrusted" and keys == ["Escape"]
    assert run(YES_PRESELECTED.replace(ROOT, spaced), spaced) == "answered" and keys == ["Enter"]
    # the start road: herdr said `agent_not_ready` and no trust step may answer: start_unproven naming the question by its fixed words (never the path, never other screen text); herdr's timeout stays no_herdr
    h = Harness(tmp_path / "a", monkeypatch, "boing")
    h.start_refusal = refusal(h.cli, "agent_not_ready", "program not ready")
    h.screen_extra = (
        "\n  Accessing workspace:\n" + ROOT + "\n"
    )  # after the marker line the harness prints
    word, detail, _ = h.start(lead_start=True)
    assert (
        word == "start_unproven"
        and "Accessing workspace:" in detail
        and ROOT not in detail
        and "no_herdr" not in detail
    )
    h = Harness(tmp_path / "a2", monkeypatch, "boing")
    h.start_refusal = refusal(h.cli, "agent_not_ready", "program not ready")
    h.screen_extra = "\nOpen https://example.test/login?token=secret123 to sign in\n"
    word, detail, _ = h.start(lead_start=True)
    assert (
        word == "start_unproven"
        and "a question we do not recognise" in detail
        and "secret123" not in detail
    )
    h = Harness(tmp_path / "a3", monkeypatch, "boing")
    h.start_refusal = refusal(h.cli, "timeout", "")
    assert h.start(lead_start=True)[0] == "no_herdr"
    # our own deadline for the herdr call is never swallowed, even with a trust step armed
    ran = []
    h = Harness(tmp_path / "a4", monkeypatch, "boing")
    h.start_refusal = h.cli.Answer("no_herdr", "herdr did not answer", code="timeout", ours=True)
    assert (
        h.start(lead_start=True, trust_step=lambda s, p: ran.append(p) or "answered")[0]
        == "no_herdr"
        and ran == []
    )
    # with a trust step it runs first; and a retry that ADOPTS a half-started pane (no refusal at all) still runs it when the screen shows the dialog, but not when it does not
    ran: list[str] = []
    h = Harness(tmp_path / "b", monkeypatch, "boing")
    h.start_refusal = refusal(h.cli, "agent_not_ready", "program not ready")
    h.start(lead_start=True, trust_step=lambda s, p: ran.append(p) or "answered")
    assert ran == ["w1:p1"]

    def unexpected(h: Harness, dialog: bool) -> list[str]:
        ran.clear()
        h.screen_extra = ("\n" + YES_PRESELECTED + "\n") if dialog else ""
        start = h.cli.agent_start

        def go(args: Any) -> Any:
            args.trust_expected = False  # the record trusts the folder: no question is expected
            return start(args)

        monkeypatch.setattr(h.cli, "agent_start", go)
        h.start(lead_start=True, trust_step=lambda s, p: ran.append(p) or "answered")
        return list(ran)

    assert unexpected(Harness(tmp_path / "c", monkeypatch, "boing"), True) == ["w1:p1"]
    assert unexpected(Harness(tmp_path / "d", monkeypatch, "boing"), False) == []
