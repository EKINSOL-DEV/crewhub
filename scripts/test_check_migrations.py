"""Classify migration text without applying it or reading a checkout."""

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import call, patch

import check_baseline_growth as baseline
from check_migrations import InventoryError, classify, main


class MigrationClassifierTests(unittest.TestCase):
    def test_only_the_structure_of_each_statement_matters(self):
        sql = """
            -- DELETE FROM notes;
            cReAtE TABLE IF NOT EXISTS "notes; log" (id INTEGER, body TEXT);
            CREATE INDEX by_id ON "notes; log" (id);
            CREATE UNIQUE INDEX IF NOT EXISTS by_body ON "notes; log" (body);
            ALTER /* DROP TABLE notes; */ TABLE "notes; log" ADD COLUMN "rename" TEXT;
            INSERT INTO "notes; log" (id, body) VALUES
                (1, 'don''t split; -- DELETE'), (2, 'ON CONFLICT DO UPDATE');
            /* UPDATE notes SET body = 'ignored'; */
        """
        rows = classify(sql)
        self.assertEqual([kind for kind, _ in rows], ["add-only"] * 5)
        for (_, description), verb in zip(rows, ["CREATE", "CREATE", "CREATE", "ALTER", "INSERT"]):
            self.assertIn(verb, description.upper())

    def test_trigger_body_is_part_of_the_definition_but_the_next_statement_is_not(self):
        rows = classify("""
            CREATE TRIGGER IF NOT EXISTS "trim_notes" AFTER INSERT ON notes
            BEGIN
                -- END; is not the end of the trigger here.
                UPDATE notes SET body = CASE WHEN id = NEW.id THEN 'END; /* still text */' ELSE body END;
                /* Another apparent end; END; */
                DELETE FROM notes WHERE body IS NULL;
            END;
            DELETE FROM notes;
        """)
        self.assertEqual([kind for kind, _ in rows], ["add-only", "not add-only"])
        self.assertIn("trim_notes", rows[0][1])
        self.assertIn("DELETE", rows[1][1].upper())

    def test_a_rebuild_cannot_hide_behind_its_first_create_or_last_index(self):
        rows = classify("""
            CREATE TABLE replacement (id INTEGER);
            INSERT INTO replacement SELECT id FROM notes;
            DROP TABLE notes;
            ALTER TABLE replacement RENAME TO notes;
            CREATE INDEX by_id ON notes (id);
        """)
        self.assertEqual(
            [kind for kind, _ in rows],
            ["add-only", "not add-only", "not add-only", "not add-only", "add-only"],
        )

    def test_changes_to_existing_data_and_unknown_or_malformed_sql_need_review(self):
        for sql in (
            "UPDATE notes SET body = 'edited';",
            "DELETE FROM notes;",
            "DROP INDEX by_id;",
            "ALTER TABLE notes DROP COLUMN body;",
            "ALTER TABLE notes RENAME COLUMN body TO title;",
            "INSERT OR REPLACE INTO notes VALUES (1, 'edited');",
            "INSERT INTO notes VALUES (1, 'edited') ON CONFLICT(id) DO UPDATE SET body=excluded.body;",
            "REPLACE INTO notes VALUES (1, 'edited');",
            "CREATE VIEW titles AS SELECT body FROM notes;",
            "CREATE TABLE;",
            "ALTER TABLE notes ADD COLUMN;",
            "ALTER TABLE notes ADD COLUMN id );",
            "CREATE TRIGGER broken AFTER INSERT ON notes BEGIN DELETE; END;",
            "INSERT INTO notes;",
            "UNKNOWN notes;",
        ):
            with self.subTest(sql=sql):
                self.assertEqual([kind for kind, _ in classify(sql)], ["not add-only"])

    def test_comments_are_empty_but_a_partial_statement_must_stop_the_inventory(self):
        self.assertEqual(classify("-- comment only;\n/* another; */"), [])
        for sql in (
            "CREATE TABLE notes (id INTEGER); DELETE FROM notes",
            "INSERT INTO notes VALUES ('unterminated;",
            "CREATE TRIGGER trim_notes AFTER INSERT ON notes BEGIN DELETE FROM notes;",
        ):
            with self.subTest(sql=sql), self.assertRaises(InventoryError):
                classify(sql)


BASE = "a" * 40
CORE_SQL = "services/api/src/crewhub_loops/db/migrations/.new.sql"
PLUGIN_SQL = "plugins/.demo/migrations/001_renamed.sql"


def addition(path, oid="b" * 40, mode="100644"):
    return f":000000 {mode} {'0' * 40} {oid} A\0{path}\0"


class InventoryTests(unittest.TestCase):
    def run_check(self, replies, actions=None):
        output = io.StringIO()
        env = {} if actions is None else {"GITHUB_ACTIONS": actions}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(baseline, "_git", side_effect=replies) as git,
            redirect_stdout(output),
        ):
            result = main()
        return result, output.getvalue(), git.call_args_list

    def test_only_a_missing_base_in_actions_produces_a_note(self):
        for before in ([], [BASE]):
            for actions in (None, "", "1", "true"):
                with self.subTest(actions=actions, before=before):
                    code, text, _ = self.run_check([*before, baseline.GitError(1, "")], actions)
                    self.assertEqual(code, 0 if actions == "true" else 1)
                    self.assertEqual("NOTE" in text, actions == "true")
        for err in (baseline.GitError(1, "detail"), baseline.GitError(128, ""), OSError("detail")):
            code, text, _ = self.run_check([err], "true")
            self.assertEqual(code, 1)
            self.assertNotIn("detail", text)

    def test_readable_base_in_actions_names_new_files_and_statements_including_renames(self):
        diff = addition(CORE_SQL) + addition(PLUGIN_SQL, "c" * 40, "100755")
        code, text, calls = self.run_check(
            [BASE, BASE, diff, "CREATE TABLE t(id);", "UPDATE t SET id=2; DELETE FROM t;"], "true"
        )
        self.assertEqual(code, 0)
        self.assertIn(f"{CORE_SQL}: add-only", text)
        self.assertIn(f"{PLUGIN_SQL}: not add-only", text)
        self.assertIn("UPDATE t", text)
        self.assertIn("DELETE FROM t", text)
        _, merge, files, core, plugin = calls
        self.assertEqual(merge, call("merge-base", "refs/remotes/origin/develop", "HEAD"))
        self.assertEqual(files.args[0], "diff")
        for flag in ("--diff-filter=A", "--no-renames", "--raw", "--no-abbrev", "-z"):
            self.assertIn(flag, files.args)
        self.assertEqual(
            files.args[-5:],
            (
                BASE,
                "HEAD",
                "--",
                ":(top,glob)services/api/src/crewhub_loops/db/migrations/*.sql",
                ":(top,glob)plugins/*/migrations/*.sql",
            ),
        )
        self.assertEqual(core, call("cat-file", "blob", "b" * 40))
        self.assertEqual(plugin, call("cat-file", "blob", "c" * 40))

    def test_no_addition_needs_no_blob(self):
        code, text, _ = self.run_check([BASE, BASE, ""])
        self.assertEqual(code, 0)
        self.assertIn("New migration files: 0", text)

    def test_unreadable_or_truncated_inventory_is_always_a_failure(self):
        row = addition(CORE_SQL)
        for replies in (
            [""],
            ["detail"],
            [BASE, baseline.GitError(1, "")],
            [BASE, row[:-1]],
            [BASE, "detail\0"],
            [BASE, row, UnicodeError("detail")],
            [BASE, row, OSError("detail")],
            [BASE, row, "UPDATE t SET x = 1"],
            [BASE, addition(CORE_SQL, mode="120000")],
            [BASE, addition(PLUGIN_SQL, mode="160000")],
            [BASE, addition("plugins/../migrations/detail.sql")],
            [BASE, addition("plugins/x/migrations/\ndetail.sql")],
        ):
            with self.subTest(replies=replies):
                code, text, _ = self.run_check([BASE, *replies], "true")
                self.assertEqual(code, 1)
                self.assertNotIn("detail", text)
