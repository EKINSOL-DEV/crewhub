"""CL-894: a test fakes the decoder's process start through the seam, `DecodeWorker(spawn=...)`, never by patching
the decode worker module's `subprocess`.

`DecodeWorker` binds `spawn=subprocess.Popen` when the class is defined, so a patch of `decode_worker.subprocess` no
longer reaches the start: the REAL process starts (conftest then refuses it, but only when that path runs). This guard
reads the test files as text (no import) and refuses the forms an honest programmer writes by accident.

Threat model (the coordinator, verbatim): a form that only a deliberate detour can break (getattr with a composed name,
monkeypatching, exec) is a P2 and does not block; one an honest programmer can write by accident blocks.
"""

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent

# The honest forms. `decode_worker` stands for the module name as a test imports it, or its full dotted path.
_MODULE = r"(?:decode_worker|crewhub_loops\.uploads\.decode_worker)"
FORMS = (
    # monkeypatch.setattr(decode_worker, "subprocess", ...) and patch.object(decode_worker, "subprocess", ...)
    re.compile(r"(?:setattr|patch\.object)\(\s*" + _MODULE + r"\s*,\s*['\"]subprocess['\"]"),
    # monkeypatch.setattr("crewhub_loops.uploads.decode_worker.subprocess...", ...) and
    # mock.patch("crewhub_loops.uploads.decode_worker.subprocess...") / patch("...decode_worker.subprocess...")
    re.compile(r"(?:setattr|patch)\(\s*['\"][\w.]*decode_worker\.subprocess\b"),
)


def finds(text: str) -> list[int]:
    """The 1-based line numbers where an honest form starts in `text`. The forms run over the whole text, so a call
    the formatter splits over lines (`\\s*` spans newlines) is found too, at the line of its opening name."""
    return sorted(
        {text.count("\n", 0, match.start()) + 1 for form in FORMS for match in form.finditer(text)}
    )


def test_no_test_patches_the_decode_workers_subprocess_module() -> None:
    found = []
    for path in sorted(TESTS.rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        text = path.read_text(encoding="utf-8")
        # a file without both names holds no form
        if "decode_worker" not in text or "subprocess" not in text:
            continue
        found += [f"{path.relative_to(TESTS)}:{n}" for n in finds(text)]
    assert not found, (
        "a test patches the decode worker's subprocess module, which the start no longer reads: "
        + ", ".join(found)
        + ": use DecodeWorker(spawn=...)"
    )


def test_the_guard_refuses_each_honest_form_and_passes_the_seam() -> None:
    refused = [
        'monkeypatch.setattr(decode_worker, "subprocess", SimpleNamespace(Popen=spawn, PIPE=-1))',
        "monkeypatch.setattr(decode_worker, 'subprocess', fake)",
        'monkeypatch.setattr("crewhub_loops.uploads.decode_worker.subprocess.Popen", spawn)',
        'monkeypatch.setattr(crewhub_loops.uploads.decode_worker, "subprocess", fake)',
        'mock.patch("crewhub_loops.uploads.decode_worker.subprocess.Popen")',
        'with patch("crewhub_loops.uploads.decode_worker.subprocess") as fake:',
        'patch.object(decode_worker, "subprocess", fake)',
        'mock.patch.object(decode_worker, "subprocess")',
        # split over lines, as ruff format writes a long call
        'monkeypatch.setattr(\n    decode_worker, "subprocess", SimpleNamespace(Popen=spawn, PIPE=-1)\n)',
        'mock.patch.object(\n    decode_worker,\n    "subprocess",\n)',
        'monkeypatch.setattr(\n    "crewhub_loops.uploads.decode_worker.subprocess.Popen", spawn\n)',
    ]
    for line in refused:
        assert finds(line) == [1], line
    assert finds('x = 1\n\nmonkeypatch.setattr(\n    decode_worker, "subprocess", fake\n)\n') == [3]
    passed = [
        'worker = decode_worker.DecodeWorker(command=["unused"], spawn=spawn)',
        'monkeypatch.setattr(decode_worker, "threading", SimpleNamespace())',
        'monkeypatch.setattr(decode_worker, "time", clock)',
        "import subprocess",
        'monkeypatch.setattr(other_module, "subprocess", fake)',
    ]
    for line in passed:
        assert finds(line) == [], line
