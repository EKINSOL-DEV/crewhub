# PyInstaller onedir spec of the crewhub sidecar (CL-297 S2). Run through build.sh. Everything is found relative to this file.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path(SPECPATH).resolve().parents[2]  # noqa: F821 - SPECPATH is given by PyInstaller
api = root / "services" / "api" / "src" / "crewhub_loops"
hidden = (
    collect_submodules("crewhub_loops")  # the routers and link modules are imported by name
    + collect_submodules("uvicorn")
    + ["httptools", "uvloop", "websockets", "multipart", "argon2", "yaml", "PIL", "tzdata"]
)
datas = [
    (str(root / "config"), "resources/config"),
    (str(root / "skills"), "resources/skills"),
    (str(root / "plugins"), "resources/plugins"),
    (str(api / "db" / "migrations"), "crewhub_loops/db/migrations"),
    (str(api / "uploads" / "decode_worker.py"), "crewhub_loops/uploads"),
    (str(root / "scripts" / "postman-watch"), "resources/scripts"),
    (str(root / "scripts" / "team-probe.py"), "resources/scripts"),
] + collect_data_files("tzdata")
HOST_TOOLS = ("crewhub_host.py", "crewhub_restore.py", "crewhub_export_watch.py")  # CL-446: our host's tools; no command of the app starts them
for client in sorted((root / "clients").glob("*.py")):  # the CLI loads its siblings by path
    if not client.name.startswith(("fake_", "smoke_", "test_", "conftest")) and client.name not in HOST_TOOLS:
        datas.append((str(client), "resources/clients"))
# CL-401: the lab's extra `serve` options are ONE module that only the lab kind freezes in (build-sidecar.sh --kind sets CHL_SIDECAR_KIND for this call only); the release names it in
# `excludes`, so even an import by name found no file
lab = os.environ.get("CHL_SIDECAR_KIND") == "lab"
web = root / "apps" / "web" / "dist"
if web.is_dir():
    datas.append((str(web), "resources/web"))

a = Analysis(  # noqa: F821
    [str(Path(SPECPATH) / "entry.py")],  # noqa: F821
    pathex=[str(root / "services" / "api" / "src"), str(Path(SPECPATH))],  # noqa: F821
    datas=datas,
    hiddenimports=[*hidden, "appkeys", "supervisor", "copydata", *(["sidecar_lab"] if lab else [])],
    excludes=["tkinter", "pytest", *([] if lab else ["sidecar_lab"])],
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="crewhub-sidecar", console=True)  # noqa: F821
coll = COLLECT(exe, a.binaries, a.datas, name="crewhub-sidecar")  # noqa: F821
