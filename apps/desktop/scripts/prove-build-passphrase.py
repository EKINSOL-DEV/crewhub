#!/usr/bin/env python3
"""CL-297 TASK 3 item 6: the update key's passphrase reaches ONLY the one `tauri build` call of build-app.sh (the coordinator: "no subprocess before it sees it; clear the export
attribute"). Outside review round 2: the config-key check (a `python3 -c` before the build) inherited the exported variable, and a `key_password` exported by the caller kept its
export attribute for every later subprocess.

REAL processes, no Mac, no real CLI: the script under test (build-app.sh, the one on the branch that has `--update-key`/`--sign-update`) runs on a MADE-UP repo with
  * `PYTHON` pointed at a wrapper that appends its whole environment to a file and then runs the real python3 (every `$py` call of the script is seen),
  * a fake Tauri CLI (`node_modules/.bin/tauri`): `--version`, `icon` (makes the four icon files) and `build`, which appends ITS environment to a file and exits 1,
    so the script stops at the build call: everything before it is what the proof is about.
Cases (counted, fail closed):
  1 refusal-path     `--kind release --sign-update` with no public key in tauri.conf.json: exit 2; no python call before the refusal holds the variable or the value
  2 build-path       a lab update build up to the CLI: no dump of a subprocess before the build call holds `BUILD_APP_KEY_PASSWORD`, `key_password` or the value;
                     the fake CLI's `build` holds `TAURI_SIGNING_PRIVATE_KEY_PASSWORD=<value>` and nothing else of the three
  3 caller-exported  the caller exports `key_password=<other value>` too: no subprocess before the build holds that name or that value either
  4 shell-state      after the script ended with a refusal, nothing was written to the checkout
  5 cli-pin          (CL-394) a CLI that says another version than the script's `tauri_cli_pin` ends in APP BUILD: NO before the icons or the build; the pinned one passes (case 2)
Usage:  python3 apps/desktop/scripts/prove-build-passphrase.py [--script PATH_TO_build-app.sh]
Prints "PASSPHRASE PROOF: YES|NO ..." as the last line. Run against a script that does NOT yet have the first-two-statements fix it says NO: that is the point.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = 5
passed: list[str] = []
failed: list[str] = []
SECRET = "pw-" + "A1b2C3d4" * 3
OTHER = "kp-" + "Z9y8X7w6" * 3


def case(name: str, ok: bool, detail: str = "") -> None:
    (passed if ok else failed).append(name)
    print("  %s: %s%s" % (name, "ok" if ok else "FAILED", (" (%s)" % detail) if detail else ""))


def pin_of(script: Path) -> str:
    """The CLI version the script pins (`tauri_cli_pin=...`): the fake CLI follows it, so a change of the pin never needs an edit here."""
    found = [line.split("=", 1)[1].strip() for line in script.read_text().splitlines() if line.startswith("tauri_cli_pin=")]
    assert len(found) == 1 and found[0], "build-app.sh must hold exactly one tauri_cli_pin= line"
    return found[0]


def make_repo(base: Path, script: Path, with_key: bool, cli_says: str | None = None) -> tuple[Path, Path, Path]:
    suffix = ("key" if with_key else "nokey") if cli_says is None else "pin"
    repo = base / ("repo-" + suffix)
    scripts = repo / "apps" / "desktop" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("build-app.sh", "bundle_tools.py", "build-sidecar.sh", "build-tmp.sh", "build_tmp.py"):
        src = script.parent / name
        if src.exists():
            (scripts / name).write_bytes(src.read_bytes())
    (scripts / "build-app.sh").write_bytes(script.read_bytes())
    # build-env.sh with BUILD_PY3 pointed at the recording wrapper (a made-up repo's copy; the real helper fixes /usr/bin/python3)
    env_text = (script.parent / "build-env.sh").read_text()
    (scripts / "build-env.sh").write_text(env_text.replace("BUILD_PY3=/usr/bin/python3", "BUILD_PY3=" + os.environ["PROVE_PY_WRAPPER"], 1))
    shell = repo / "apps" / "desktop" / "src-tauri"
    (shell / "icons").mkdir(parents=True)
    (shell / "icons" / "icon.png").write_bytes(b"x")
    updater = ', "plugins": {"updater": {"pubkey": "PUBLIC-KEY-TEXT", "endpoints": ["https://example.invalid/"]}}' if with_key else ""
    (shell / "tauri.conf.json").write_text(
        '{"productName": "Crewhub", "version": "0.1.0", "identifier": "be.ekinsol.crewhub", "bundle": {"active": false}%s}\n' % updater
    )
    (shell / "Cargo.lock").write_text("# a placeholder: the script only checks that it exists\n")
    # a sidecar folder that passes the script's checks (program, resources/web/index.html)
    side = base / ("sidecar-" + suffix) / "dist" / "crewhub-sidecar"
    (side / "_internal" / "resources" / "web").mkdir(parents=True)
    (side / "crewhub-sidecar").write_text("#!/bin/sh\n")
    (side / "crewhub-sidecar").chmod(0o755)
    (side / "_internal" / "resources" / "web" / "index.html").write_text("<html></html>")
    # the fake CLI, which stops the script AT the build call after writing what it saw
    cli = base / ("cli-key" if with_key else "cli-nokey") if cli_says is None else base / "cli-other-version"
    bin_dir = cli / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    dump = base / "cli-dumps.txt"
    (bin_dir / "tauri").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  --version) echo "tauri-cli %s" ;;\n'
        '  icon) out=; while [ $# -gt 0 ]; do [ "$1" = --output ] && out=$2; shift; done; mkdir -p "$out"; '
        'for n in 32x32.png 128x128.png "128x128@2x.png" icon.icns; do echo x > "$out/$n"; done ;;\n'
        '  build) { echo "== CLI build"; env; } >> "%s"; exit 1 ;;\n'
        "esac\n" % (cli_says or pin_of(script), dump)
    )
    (bin_dir / "tauri").chmod(0o755)
    return repo, side.parent.parent, cli


def make_python_wrapper(base: Path) -> tuple[Path, Path]:
    dump = base / "python-dumps.txt"
    real = subprocess.run(["/usr/bin/env", "python3", "-c", "import sys; print(sys.executable)"], capture_output=True, text=True, check=True).stdout.strip()
    wrapper = base / "python-wrapper.sh"
    wrapper.write_text('#!/bin/sh\n{ echo "== python $*"; env; } >> "%s"\nexec "%s" "$@"\n' % (dump, real))
    wrapper.chmod(0o755)
    return wrapper, dump


def run_script(script_in_repo: Path, args: list[str], extra_env: dict[str, str], wrapper: Path) -> tuple[int, str]:
    # the ONE entry (CL-323 b): nothing but HOME and what the caller names; the wrapper is wired in through make_repo's copy of build-env.sh
    r = subprocess.run(
        ["/usr/bin/env", "-i", "HOME=" + os.environ["HOME"], *("%s=%s" % kv for kv in extra_env.items()), "/bin/bash", "--noprofile", "--norc", str(script_in_repo), *args],
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    return r.returncode, r.stdout + r.stderr


def leaks(dump: Path, names: tuple[str, ...], values: tuple[str, ...]) -> list[str]:
    text = dump.read_text() if dump.exists() else ""
    found = [n for n in names if any(line.startswith(n + "=") for line in text.splitlines())]
    found += [v for v in values if v in text]
    return found


def main() -> int:
    script = HERE / "build-app.sh"
    if "--script" in sys.argv:
        script = Path(sys.argv[sys.argv.index("--script") + 1]).resolve()
    with tempfile.TemporaryDirectory(prefix="passphrase-proof-") as t:
        base = Path(os.path.realpath(t))
        wrapper, pydump = make_python_wrapper(base)
        os.environ["PROVE_PY_WRAPPER"] = str(wrapper)
        names = ("BUILD_APP_KEY_PASSWORD", "key_password")

        # 1 the refusal path (a release signing build without a config key: the check runs a python call before anything else)
        repo, _side, cli = make_repo(base, script, with_key=False)
        key = base / "release.key"
        key.write_text("")
        code, out = run_script(
            repo / "apps/desktop/scripts/build-app.sh",
            ["--kind", "release", "--sign-update", "--update-key", str(key), "--out", str(base / "o1")],
            {"BUILD_APP_KEY_PASSWORD": SECRET}, wrapper,
        )  # fmt: skip
        found = leaks(pydump, names, (SECRET,))
        ran = pydump.exists() and "== python" in pydump.read_text()
        case("refusal-path", code == 2 and not found, "exit %d; python calls seen: %s (TASK-4 step A refuses --sign-update before any); leaked: %s" % (code, ran, found or "none"))

        # 2 the build path: up to the CLI's build call, in a repo whose config HAS a public key
        pydump.unlink(missing_ok=True)
        (base / "cli-dumps.txt").unlink(missing_ok=True)
        repo, side, cli = make_repo(base, script, with_key=True)
        pub = base / "good.key.pub"
        pub.write_text("PUBLIC-KEY-TEXT")
        privkey = base / "good.key"
        privkey.write_text("")
        code, out = run_script(
            repo / "apps/desktop/scripts/build-app.sh",
            ["--kind", "lab", "--out", str(base / "o2"), "--cli", str(cli), "--sidecar", str(side), "--update-pubkey", str(pub), "--update-key", str(privkey),
             "--update-endpoint", "http://127.0.0.1:1/latest.json"],
            {"BUILD_APP_KEY_PASSWORD": SECRET}, wrapper,
        )  # fmt: skip
        before = leaks(pydump, names + ("TAURI_SIGNING_PRIVATE_KEY_PASSWORD",), (SECRET,))
        cli_dump = (base / "cli-dumps.txt").read_text() if (base / "cli-dumps.txt").exists() else ""
        only_there = ("TAURI_SIGNING_PRIVATE_KEY_PASSWORD=" + SECRET) in cli_dump and not leaks(base / "cli-dumps.txt", names, ())
        reached = "== CLI build" in cli_dump
        case(
            "build-path",
            reached and not before and only_there,
            "the build call %s; leaked before it: %s; seen by the build call only as the signing variable: %s" % ("reached" if reached else "NOT reached: " + out[-120:], before or "none", only_there),
        )

        # 3 the caller ALSO exports `key_password`: it must not reach any subprocess before the build either (the export attribute survives an assignment)
        pydump.unlink(missing_ok=True)
        (base / "cli-dumps.txt").unlink(missing_ok=True)
        code, out = run_script(
            repo / "apps/desktop/scripts/build-app.sh",
            ["--kind", "lab", "--out", str(base / "o3"), "--cli", str(cli), "--sidecar", str(side), "--update-pubkey", str(pub), "--update-key", str(privkey),
             "--update-endpoint", "http://127.0.0.1:1/latest.json"],
            {"BUILD_APP_KEY_PASSWORD": SECRET, "key_password": OTHER}, wrapper,
        )  # fmt: skip
        # since CL-323 b the fingerprint refuses an exported `key_password` outright (it is not on the fixed list): nothing runs, nothing reaches any subprocess
        found = leaks(pydump, names, (SECRET, OTHER))
        cli_dump = (base / "cli-dumps.txt").read_text() if (base / "cli-dumps.txt").exists() else ""
        in_cli = [v for v in (OTHER, SECRET) if v in cli_dump]
        case("caller-exported-key_password-refused", code == 2 and "key_password" in out and "single entry" in out and not found and not in_cli, "exit %d; leaked: %s" % (code, found + in_cli or "none"))

        # 4 the checkout of the made-up repo holds nothing the script should not have written (the refusal wrote nothing)
        written = [p.name for p in (repo / "apps" / "desktop" / "src-tauri").iterdir() if p.name not in ("icons", "tauri.conf.json", "Cargo.lock", "gen")]
        case("nothing-written-in-the-shell-folder", not written, str(written))

        # 5 (CL-394) a CLI of another version than the pin: the build is refused before the icons and before the build call
        (base / "cli-dumps.txt").unlink(missing_ok=True)
        repo, side, other = make_repo(base, script, with_key=True, cli_says="0.0.0-other")
        code, out = run_script(
            repo / "apps/desktop/scripts/build-app.sh",
            ["--kind", "lab", "--out", str(base / "o5"), "--cli", str(other), "--sidecar", str(side)],
            {}, wrapper,
        )  # fmt: skip
        cli_dump = (base / "cli-dumps.txt").read_text() if (base / "cli-dumps.txt").exists() else ""
        last = out.strip().splitlines()[-1] if out.strip() else ""
        case("cli-pin", code == 1 and last.startswith("APP BUILD: NO") and "the pin is 'tauri-cli %s'" % pin_of(script) in last and "== CLI build" not in cli_dump, "exit %d; last line: %s" % (code, last[:160]))

    total = len(passed) + len(failed)
    if not failed and len(passed) == EXPECTED:
        print("PASSPHRASE PROOF: YES (%d of %d cases ran and passed)" % (len(passed), EXPECTED))
        return 0
    print("PASSPHRASE PROOF: NO (%d of %d cases passed; failed: %s)" % (len(passed), EXPECTED, " ".join(failed) or "only %d ran" % total))
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        print("PASSPHRASE PROOF: NO (the proof itself failed: %s %s)" % (type(exc).__name__, exc))
        sys.exit(1)
