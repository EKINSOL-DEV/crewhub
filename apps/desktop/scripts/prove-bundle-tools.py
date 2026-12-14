#!/usr/bin/env python3
"""CL-297: the proof of the parts of the bundle script that CAN be proven off the Mac (build-app.sh's refusals, bundle_tools.py), with real files and no CLI.

What it does NOT prove (the Mac proof m10b does): that `tauri build` makes the bundle, what the bundler does to the sidecar folder, `codesign`, the dmg.

It runs the real scripts as subprocesses on a MADE-UP repo under a temp folder (the two scripts copied; a `tauri.conf.json` without an updater section;
no `apps/web/dist`): every refusal build-app.sh makes BEFORE it builds anything, and the tools against real trees. FAIL CLOSED: YES only when every counted
case ran and passed.

  python3 apps/desktop/scripts/prove-bundle-tools.py [--python PYTHON_WITH_PYINSTALLER]
Prints "BUNDLE TOOLS PROOF: YES|NO ..." as the last line. The two frozen-code cases need a PyInstaller (--python); without one they FAIL, they are never skipped.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = 12
passed: list[str] = []
failed: list[str] = []
MACHO = b"\xcf\xfa\xed\xfe" + b"\x00" * 60


def case(name: str, ok: bool, detail: str = "") -> None:
    (passed if ok else failed).append(name)
    print("  %s: %s%s" % (name, "ok" if ok else "FAILED", (" (%s)" % detail) if detail else ""))


def run(cmd, env=None, cwd=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith(("APPLE_", "CARGO_", "RUSTFLAGS", "RUSTC_", "TAURI_"))}
    e.update(env or {})
    r = subprocess.run(cmd, capture_output=True, text=True, env=e, cwd=cwd, timeout=300)
    return r.returncode, (r.stdout + r.stderr)


def enter(cmd, env=None):
    """The ONE entry (CL-323 b): `env -i HOME=... /bin/bash --noprofile --norc <script> ...`; `env` adds names the careless caller exported (they must be refused)."""
    extra = ["%s=%s" % kv for kv in (env or {}).items()]
    return run(["/usr/bin/env", "-i", "HOME=" + os.environ["HOME"], *extra, "/bin/bash", "--noprofile", "--norc", *cmd])


def last(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def make_repo(base: Path) -> Path:
    repo = base / "repo"
    scripts = repo / "apps" / "desktop" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("build-app.sh", "build-env.sh", "build-tmp.sh", "build_tmp.py", "bundle_tools.py"):
        shutil.copy2(HERE / name, scripts / name)
    shell = repo / "apps" / "desktop" / "src-tauri"
    shell.mkdir(parents=True)
    (shell / "tauri.conf.json").write_text('{"productName": "Crewhub", "version": "0.1.0", "identifier": "be.ekinsol.crewhub", "bundle": {"active": false}}\n')
    return repo


def main() -> int:
    python = sys.executable
    if "--python" in sys.argv:
        python = sys.argv[sys.argv.index("--python") + 1]
    with tempfile.TemporaryDirectory(prefix="bundle-proof-") as t:
        base = Path(os.path.realpath(t))
        repo = make_repo(base)
        build = str(repo / "apps" / "desktop" / "scripts" / "build-app.sh")
        tools = str(repo / "apps" / "desktop" / "scripts" / "bundle_tools.py")
        shell = repo / "apps" / "desktop" / "src-tauri"
        conf_before = (shell / "tauri.conf.json").read_bytes()
        out = base / "out"

        # 1 bad arguments are refused with exit 2, and nothing is written
        bad = [
            [build],
            [build, "--kind", "debug", "--out", str(out)],
            [build, "--kind", "lab"],
            [build, "--kind", "lab", "--out", str(shell / "x")],  # inside the shell's own folder
            [build, "--kind", "lab", "--out", str(base)],  # the parent of the checkout
            [build, "--kind", "lab", "--out", str(out), "--version", "latest"],
            [build, "--kind", "lab", "--out", str(out), "--bogus"],
            [build, "--kind", "release", "--out", str(out), "--update-pubkey", "a", "--update-key", "b", "--update-endpoint", "http://127.0.0.1:1/"],  # a release's key is the config's
        ]
        results = [enter(c) for c in bad]
        ok = all(rc == 2 and last(o).startswith("APP BUILD: NO") for rc, o in results) and not (shell / "x").exists() and not out.exists()
        case("build-refuses-bad-arguments", ok, ",".join(str(rc) for rc, _ in results))

        # 2 anything else in the environment (also what changes the bundle or who signed it) is refused by NAME before anything is built (the fingerprint, CL-323 b)
        refusals = []
        for var in ("APPLE_SIGNING_IDENTITY", "APPLE_ID", "RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_TARGET", "CARGO_PROFILE_RELEASE_DEBUG", "RUSTC_WRAPPER", "PATH", "TMPDIR", "UV", "PYTHON", "BASH_ENV"):
            rc, o = enter([build, "--kind", "release", "--out", str(base / ("o-" + var))], {var: "x"})
            refusals.append(rc == 2 and var in o and last(o).startswith("APP BUILD: NO") and not (base / ("o-" + var) / "app").exists())
        case("build-refuses-ambient-apple-and-rust-flags", all(refusals), str(refusals))

        # 3 a cargo configuration with build-shaping keys, above the shell's folder or in CARGO_HOME, is refused
        (repo / ".cargo").mkdir()
        (repo / ".cargo" / "config.toml").write_text('[build]\nrustflags = ["--cfg", "feature=\\"lab\\""]\n')
        rc1, o1 = enter([build, "--kind", "release", "--out", str(base / "o-cfg")])
        (repo / ".cargo" / "config.toml").unlink()
        (repo / ".cargo").rmdir()
        home = base / "cargo-home"
        home.mkdir()
        (home / "config.toml").write_text("[env]\nFOO = 'bar'\n")
        rc2, o2 = enter([build, "--kind", "release", "--out", str(base / "o-cfg2"), "--cargo-home", str(home)])
        ok = rc1 == 2 and rc2 == 2 and "cargo configuration with build-shaping keys" in o1 and "cargo configuration with build-shaping keys" in o2
        case("build-refuses-cargo-config-with-build-shaping-keys", ok, "%d %d" % (rc1, rc2))

        # 4 a release update build without a public key in tauri.conf.json is refused (an archive nothing can verify), and the file is not changed
        key = base / "not-a-key"
        key.write_text("")
        rc, o = enter([build, "--kind", "release", "--sign-update", "--update-key", str(key), "--out", str(base / "o-sign")], {"BUILD_APP_KEY_PASSWORD": "placeholder"})
        ok = rc == 2 and "--sign-update is refused in TASK-4 step A" in o and not (base / "o-sign").exists() and (shell / "tauri.conf.json").read_bytes() == conf_before
        case("release-update-build-refused-without-a-config-key", ok, last(o)[:90])

        # 4b started any other way (a plain `bash build-app.sh`, an exported function) the script refuses before it does anything
        rc_plain, o_plain = run(["bash", build, "--kind", "release", "--out", str(base / "o-plain")])
        rc_fn, o_fn = run(["/usr/bin/env", "-i", "HOME=" + os.environ["HOME"], "BASH_FUNC_unset%%=() { :; }", "/bin/bash", "--noprofile", "--norc", build, "--kind", "release", "--out", str(base / "o-fn")])
        ok = rc_plain == 2 and rc_fn == 2 and "single entry" in o_plain and "BASH_FUNC_unset" in o_fn and not (base / "o-plain").exists() and not (base / "o-fn").exists()
        case("build-refuses-a-start-outside-the-single-entry", ok, "%d %d" % (rc_plain, rc_fn))

        # 5 the digest sees content, mode and a link's target
        d1 = base / "d1"
        d1.mkdir()
        (d1 / "f").write_text("x")
        os.symlink("f", d1 / "l")
        rc, a = run([python, tools, "digest", str(d1)])
        (d1 / "f").chmod(0o700)
        _, b = run([python, tools, "digest", str(d1)])
        os.unlink(d1 / "l")
        os.symlink("g", d1 / "l")
        _, c = run([python, tools, "digest", str(d1)])
        case("digest-sees-mode-and-link-target", rc == 0 and len({a.split()[0], b.split()[0], c.split()[0]}) == 3, a.split()[1] + " entries")

        # 6 the Mach-O finder: magic bytes, a fat header, a Java class is not one, symlinks are skipped, inside-out order
        probe = base / "finder" / "P.app"
        (probe / "Contents" / "MacOS").mkdir(parents=True)
        (probe / "Contents" / "Frameworks" / "a" / "b").mkdir(parents=True)
        (probe / "Contents" / "MacOS" / "exe").write_bytes(MACHO)
        (probe / "Contents" / "Frameworks" / "a" / "b" / "deep.so").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x02" + b"\0" * 8)
        (probe / "Contents" / "Frameworks" / "top.dylib").write_bytes(b"\xce\xfa\xed\xfe" + b"\0" * 8)
        (probe / "Contents" / "Frameworks" / "Hello.class").write_bytes(b"\xca\xfe\xba\xbe\x00\x00\x00\x34" + b"\0" * 8)
        os.symlink("top.dylib", probe / "Contents" / "Frameworks" / "alias.dylib")
        rc, o = run([python, tools, "macho", str(probe)])
        want = ["Contents/Frameworks/a/b/deep.so", "Contents/Frameworks/top.dylib", "Contents/MacOS/exe"]
        case("macho-finder", rc == 0 and o.split() == want, " ".join(o.split()))

        # 7 the search: plain, UTF-16, a zip member, a NAME, a link target; a clean tree is exit 0; an empty tree is exit 3
        s = base / "s"
        needles = ["crewhub-desktop-lab", "CHL_UPDATE_ANSWER"]
        (s / "plain").mkdir(parents=True)
        (s / "plain" / "a.bin").write_bytes(b"\0\0xx crewhub-desktop-lab yy")
        (s / "wide").mkdir()
        (s / "wide" / "w.bin").write_bytes("CHL_UPDATE_ANSWER".encode("utf-16-le"))
        (s / "zip").mkdir()
        with zipfile.ZipFile(s / "zip" / "z.zip", "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("inner/code.pyc", b"..." + b"crewhub-desktop-lab" * 3)
        (s / "names").mkdir()
        (s / "names" / "crewhub-desktop-lab").write_text("")
        (s / "links").mkdir()
        os.symlink("CHL_UPDATE_ANSWER", s / "links" / "l")
        hits = {}
        for sub in ("plain", "wide", "zip", "names", "links"):
            rc, o = run([python, tools, "search", str(s / sub)] + needles)
            hits[sub] = rc == 1 and "FOUND" in o
        clean = base / "clean"
        clean.mkdir()
        (clean / "f").write_text("nothing here")
        rc_clean, _ = run([python, tools, "search", str(clean)] + needles)
        empty = base / "empty"
        empty.mkdir()
        rc_empty, _ = run([python, tools, "search", str(empty)] + needles)
        case("search-plain-wide-zip-name-link", all(hits.values()) and rc_clean == 0 and rc_empty == 3, str(hits))

        # 8..10 what a plain byte search cannot see: the compressed Python code inside a PyInstaller folder (needs a PyInstaller: --python)
        pyi = base / "pyi"
        pyi.mkdir()
        (pyi / "marker.py").write_text('SECRET = "crewhub-desktop-lab hidden in frozen code"\n')
        (pyi / "nsp").mkdir()  # a PEP-420 namespace package: no __init__.py; PyInstaller stores it as an entry with NO data
        (pyi / "nsp" / "inner.py").write_text("VALUE = 1\n")
        (pyi / "main.py").write_text("import marker\nimport nsp.inner\nprint(len(marker.SECRET), nsp.inner.VALUE)\n")
        rc, o = run([python, "-m", "PyInstaller", "-y", "--distpath", str(pyi / "dist"), "--workpath", str(pyi / "work"), "--specpath", str(pyi), str(pyi / "main.py")], cwd=str(pyi))
        if rc != 0:
            for name in ("search-sees-frozen-code", "plain-grep-misses-frozen-code", "search-clean-frozen-folder-is-none-and-counts-empty-packages"):
                case(name, False, "no PyInstaller for %s (pass --python): %s" % (python, last(o)[:80]))
        else:
            plain = any(p.is_file() and not p.is_symlink() and b"crewhub-desktop-lab" in p.read_bytes() for p in (pyi / "dist").rglob("*"))
            rc1, o1 = run([python, tools, "search", str(pyi / "dist")] + needles)
            case("search-sees-frozen-code", rc1 == 1 and "frozen module marker" in o1, last(o1))
            case("plain-grep-misses-frozen-code", plain is False, "a plain byte search of the same folder found %s" % ("it (!)" if plain else "nothing: the reason for the reader"))
            (pyi / "marker.py").write_text('SECRET = "nothing"\n')
            shutil.rmtree(pyi / "dist")
            rc, o = run([python, "-m", "PyInstaller", "-y", "--distpath", str(pyi / "dist"), "--workpath", str(pyi / "work2"), "--specpath", str(pyi), str(pyi / "main.py")], cwd=str(pyi))
            rc2, o2 = run([python, tools, "search", str(pyi / "dist")] + needles)
            empties = re.search(r"empty-namespace-packages=(\d+)", o2)
            ok = rc == 0 and rc2 == 0 and empties is not None and int(empties.group(1)) >= 1
            case("search-clean-frozen-folder-is-none-and-counts-empty-packages", ok, last(o2))

        # 11 the empty-entry rule: ONLY a namespace package whose table-of-contents length is 0 counts as "nothing to search"
        sys.path.insert(0, str(HERE))
        import bundle_tools  # noqa: E402

        rules = [
            bundle_tools.pyz_entry_is_empty((3, 100, 0)) is True,
            bundle_tools.pyz_entry_is_empty((3, 100, 7)) is False,
            bundle_tools.pyz_entry_is_empty((0, 100, 0)) is False,
            bundle_tools.pyz_entry_is_empty((1, 100, 0)) is False,
            bundle_tools.pyz_entry_is_empty(None) is False,
        ]
        case("empty-entry-rule-is-per-entry", all(rules), str(rules))

    total = len(passed) + len(failed)
    if not failed and len(passed) == EXPECTED:
        print("BUNDLE TOOLS PROOF: YES (%d of %d cases ran and passed)" % (len(passed), EXPECTED))
        return 0
    print("BUNDLE TOOLS PROOF: NO (%d of %d cases passed; failed: %s)" % (len(passed), EXPECTED, " ".join(failed) or ("only %d ran" % total)))
    return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        print("BUNDLE TOOLS PROOF: NO (the proof itself failed: %s %s)" % (type(exc).__name__, exc))
        sys.exit(1)
