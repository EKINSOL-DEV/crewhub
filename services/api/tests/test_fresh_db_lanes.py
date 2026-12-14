"""CL-268: a database seeded FRESH owns its lanes (`lanes_authority = 'db'` from the seed), so the lead road can write a lane row; a database that already
holds rows keeps reading as `files` (nothing here touches an existing installation)."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from conftest import TEST_HOME as HOME
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain import agents, export
from crewhub_loops.seed.config_loader import seed_all
from crewhub_loops.timeutil import now_iso

GENERIC = Path(__file__).resolve().parents[3] / "config" / "generic"
OWNER = Principal(id="owner", kind="user", display_name="Owner", via="session", role="admin")


def lane(db: Database, name: str) -> dict:
    return agents.upsert_lane(
        db,
        None,
        actor=OWNER,
        name=name,
        session="default",
        pane="p1",
        kind="claude",
        model="opus",
        effort="medium",
        cwd=f"{HOME}/proj",
        account_dir=None,
        account_id=1,
    )


def test_a_fresh_database_owns_its_lanes_and_an_old_one_does_not() -> None:
    fresh = Database(":memory:")
    migrate(fresh.conn)
    seed_all(
        fresh, GENERIC, lead_name="crewhub-lead", lead_session="default"
    )  # names set: as before CL-303
    assert agents.lanes_authority(fresh) == "db"
    with fresh.write() as conn:  # the first admin is made in the browser after the seed
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('owner', 'user', 'Owner', ?)",
            (now_iso(),),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES ('owner', 'admin', ?)",
            (now_iso(),),
        )
    made = export.create(
        fresh, {name: "" for name in export.FILES}, "owner"
    )  # the export, once, on a fresh database
    assert made["generation"]["authority"] == "db"
    lane(fresh, "crewhub-lead")  # the lead road writes its lane row: no 409 authority_files
    seed_all(
        fresh, GENERIC, lead_name="crewhub-lead", lead_session="default"
    )  # a restart: the marker is there, nothing changes
    assert agents.lanes_authority(fresh) == "db"

    old = Database(
        ":memory:"
    )  # an installation made before: it holds an agent, has no marker and no authority row
    migrate(old.conn)
    now = now_iso()
    with old.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('crewhub-lead', 'agent', 'crewhub-lead', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('crewhub-lead', 'default', 'lead')"
        )
    seed_all(old, GENERIC)
    assert agents.lanes_authority(old) == "files"
    with pytest.raises(ApiError) as refused:
        lane(old, "crewhub-lead")
    assert refused.value.code == "authority_files"


class World:
    """A fresh database and a host (two temp directories) whose `agents.tsv` may be another installation's."""

    def __init__(self, tmp_path: Path, name: str, existing: str | None) -> None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients"))
        try:
            import crewhub  # noqa: PLC0415
        except SystemExit:
            pytest.skip(
                "the CLI refuses to load from this checkout (a directory above it is writable by others)"
            )
        self.cli = crewhub
        self.cfg, self.ops = tmp_path / name / "cfg", tmp_path / name / "ops"
        for directory in (self.cfg, self.ops):
            directory.mkdir(parents=True, mode=0o700)
        if existing is not None:
            (self.cfg / "agents.tsv").write_text(existing)
        self.db = Database(":memory:")
        migrate(self.db.conn)
        seed_all(self.db, GENERIC)
        with self.db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at) VALUES ('owner', 'user', 'Owner', ?)",
                (now_iso(),),
            )
            conn.execute(
                "INSERT INTO users (principal_id, role, updated_at) VALUES ('owner', 'admin', ?)",
                (now_iso(),),
            )
        self.dirs = crewhub.ExportDirs(
            argparse.Namespace(cfg_dir=str(self.cfg), ops_dir=str(self.ops))
        )

    def generation(self) -> tuple[str, str]:
        """Export the database against the files of the host: (the generation id, the origin the API said)."""
        got = export.create(self.db, self.cli.read_sources(self.dirs), "owner")
        ident, _ = self.cli.write_bundle(self.dirs, got)
        return ident, got["generation"]["authorityOrigin"]

    def api(self, up: bool = True) -> Any:
        """The API as far as the install asks it: which generations THIS database made."""
        world = self

        class Api:
            def request(self, method: str, path: str) -> dict:
                found = world.db.query_one(
                    "SELECT 1 FROM export_generations WHERE id = ?", (path.rsplit("=", 1)[1],)
                )
                if not up or found is None:
                    raise world.cli.CliError("no", status=404 if up else None)
                return {}

        return Api()

    def install(self, ident: str, origin: str | None, api: Any = None) -> None:
        confirmed = None if api is None else self.cli.marker_generation_confirmed(api, self.dirs)
        self.cli.install_generation(self.dirs, ident, origin, confirmed)

    def refused(self, ident: str, origin: str | None, api: Any = None) -> bool:
        before = (self.cfg / "agents.tsv").read_bytes()
        try:
            self.install(ident, origin, api)
        except self.cli.CliError as exc:
            assert "not written by this installation" in str(exc)
            assert (self.cfg / "agents.tsv").read_bytes() == before  # nothing written
            return True
        return False


def test_a_fresh_database_installs_only_over_files_it_last_installed(tmp_path: Path) -> None:
    """CL-268 round 2. The origin is the API's answer of the same command, never the manifest; an existing file is accepted only when the marker names a generation the API
    confirms and its recorded checksum is the file now. This guards against an ACCIDENT (a fresh instance on a host with another installation's files), not against a
    person who edits files as the same user."""
    foreign = "# the inventory of another installation\n"
    w = World(tmp_path, "a", foreign)
    ident, origin = w.generation()
    assert origin == "fresh"
    marker = w.cfg / "crewhub-export.json"
    assert w.refused(ident, "fresh", w.api())  # no marker
    marker.write_text("{}")
    assert w.refused(ident, "fresh", w.api())  # a marker with no generation
    marker.write_text(json.dumps({"v": 1, "generation": ident, "complete": True, "files": {}}))
    assert w.refused(
        ident, "fresh", w.api()
    )  # a marker that names THIS generation before this installation wrote the files: no checksums
    marker.write_text(
        json.dumps(
            {
                "v": 1,
                "generation": ident,
                "complete": True,
                "files": {"agents.tsv": {"sha256": "0" * 64}},
            }
        )
    )
    assert w.refused(ident, "fresh", w.api())  # a different checksum
    other = {
        "v": 1,
        "generation": "eg_AAAAAAAAAAAA",
        "complete": True,
        "files": {"agents.tsv": {"sha256": hashlib.sha256(foreign.encode()).hexdigest()}},
    }
    marker.write_text(
        json.dumps(other)
    )  # ANOTHER installation's marker, whose checksum matches the file: this database never made that generation
    assert w.refused(ident, "fresh", w.api())
    marker.write_text(
        json.dumps({**other, "generation": ident})
    )  # matching checksum, this generation, but offline: nothing is confirmed
    assert w.refused(ident, None)
    assert w.refused(ident, None, None)  # offline: no answer = fresh, and nothing confirmed
    assert w.refused(ident, "fresh", w.api(up=False))  # the API cannot be asked: not confirmed
    marker.write_text("{}")
    manifest = w.cfg / "crewhub-export" / ident / "bundle.json"
    body = json.loads(manifest.read_text())
    manifest.write_text(
        json.dumps({**body, "authorityOrigin": "cutover"})
    )  # a manifest that lies, or one without the field: never asked
    assert w.refused(ident, "fresh", w.api())
    marker.unlink()
    w.dirs.close()

    w = World(
        tmp_path, "b", None
    )  # no host file: installs as today, and the honest re-install follows
    first, _ = w.generation()
    w.install(first, "fresh", w.api())
    assert (w.cfg / "crewhub-export.json").exists()
    second, _ = w.generation()
    w.install(second, "fresh", w.api())  # the files are what this installation last installed
    # the documented repair (`verify-export --install GENERATION`, offline: origin unknown): one target file damaged after its install
    installed = (w.cfg / "agents.tsv").read_bytes()
    marker_file = w.cfg / "crewhub-export.json"
    kept = marker_file.read_text()
    (w.cfg / "agents.tsv").write_text("# damaged by hand\n")
    w.install(
        second, None
    )  # the marker names `second` and records what this bundle installs: repaired, whatever is on disk
    assert (w.cfg / "agents.tsv").read_bytes() == installed
    (w.cfg / "agents.tsv").write_text("# damaged again\n")
    other = json.loads(kept)
    other["generation"] = "eg_AAAAAAAAAAAA"
    marker_file.write_text(json.dumps(other))
    assert w.refused(
        second, None
    )  # a marker of another generation (this bundle's checksums, another id): refused, nothing written
    wrong = json.loads(kept)
    wrong["files"]["agents.tsv"]["sha256"] = "0" * 64
    marker_file.write_text(json.dumps(wrong))
    assert w.refused(
        second, None
    )  # the right generation, but the marker records other bytes than this bundle installs
    marker_file.write_text("{}")
    assert w.refused(second, None)  # a marker that says nothing
    marker_file.write_text(kept)  # and the honest marker still repairs it
    w.install(second, None)
    assert (w.cfg / "agents.tsv").read_bytes() == installed
    w.dirs.close()

    w = World(
        tmp_path, "c", foreign
    )  # an existing installation (origin cutover): unchanged, the foreign file is replaced as before
    ident, _ = w.generation()
    w.install(ident, "cutover")
    assert (w.cfg / "crewhub-export.json").exists()
    w.dirs.close()
