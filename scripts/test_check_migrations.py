"""Classify migration text without applying it or reading a checkout."""

import ast
import io
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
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
LIST = "scripts/migrations-not-additive.txt"
ENTRY = f"100644 blob {'e' * 40}\t{LIST}\0"


def addition(path, oid="b" * 40, mode="100644"):
    return f":000000 {mode} {'0' * 40} {oid} A\0{path}\0"


class ExceptionListTests(unittest.TestCase):
    def test_the_exception_list_is_a_string_literal_in_the_growth_checks_files(self):
        """The merge tool reads FILES from the source as string literals only, never by running it."""
        tree = ast.parse(Path(baseline.__file__).read_text(encoding="utf-8"))
        (files,) = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "FILES" for t in node.targets)
        ]
        self.assertIsInstance(files, ast.Tuple)
        self.assertTrue(all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in files.elts))
        self.assertIn(baseline.MIGRATION_EXCEPTIONS, [e.value for e in files.elts])


class InventoryTests(unittest.TestCase):
    def run_check(self, replies, actions=None, *, listed="", entry=ENTRY):
        output = io.StringIO()
        env = {} if actions is None else {"GITHUB_ACTIONS": actions}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(baseline, "_git", side_effect=[entry, listed, *replies]) as git,
            redirect_stdout(output),
        ):
            result = main()
        self.assertEqual(git.call_args_list[0], call("ls-tree", "-z", "HEAD", "--", LIST))
        if entry == ENTRY:
            self.assertEqual(git.call_args_list[1], call("cat-file", "blob", "e" * 40))
        return result, output.getvalue(), git.call_args_list[2:]

    def test_empty_list_permits_an_additive_migration(self):
        code, text, _ = self.run_check([BASE, BASE, addition(CORE_SQL), "CREATE TABLE t(id);"])
        self.assertEqual(code, 0)
        self.assertIn(f"{CORE_SQL}: add-only", text)

    def test_missing_or_unreadable_list_fails_even_in_shallow_ci(self):
        for entry in (
            "",
            ENTRY.replace("100644", "120000"),
            baseline.GitError(1, "detail"),
        ):
            with self.subTest(entry=entry):
                code, text, _ = self.run_check([baseline.GitError(1, "")], "true", entry=entry)
                self.assertEqual(code, 1)
                self.assertIn(LIST, text)
                self.assertNotIn("detail", text)
        for listed in (
            UnicodeError(),
            CORE_SQL,
            f"{CORE_SQL} #  ",
            ".new.sql # no path",
        ):
            with self.subTest(listed=listed):
                code, text, _ = self.run_check([BASE, BASE, ""], listed=listed)
                self.assertEqual(code, 1)
                self.assertIn(LIST, text)

    def test_exception_applies_to_one_path_and_preserves_the_evidence(self):
        revisions = [BASE, BASE, addition(PLUGIN_SQL), "DROP TABLE notes;"]
        allowed = f"{PLUGIN_SQL} # retire the old table\n"
        for listed, expected in (("", 1), (allowed, 0)):
            with self.subTest(listed=listed):
                code, text, _ = self.run_check(revisions, listed=listed)
                self.assertEqual(code, expected)
                self.assertEqual("FAIL:" in text, expected == 1)
                self.assertIn(f"{PLUGIN_SQL}: not add-only", text)
                self.assertIn("1. not add-only: DROP TABLE notes", text)

    def test_identical_blob_moved_to_another_plugin_needs_a_new_exception(self):
        moved = PLUGIN_SQL.replace(".demo/", "other/")
        listed = f"{PLUGIN_SQL} # retire the old table\n"
        for path, expected in ((PLUGIN_SQL, 0), (moved, 1)):
            with self.subTest(path=path):
                code, text, calls = self.run_check(
                    [BASE, BASE, addition(path), "DROP TABLE notes;"], listed=listed
                )
                self.assertEqual(code, expected)
                self.assertIn(f"{path}: not add-only", text)
                self.assertIn("--no-renames", calls[2].args)
                self.assertEqual(calls[-1], call("cat-file", "blob", "b" * 40))

    def test_first_entry_against_an_absent_list_needs_review(self):
        self.assertIn(LIST, baseline.FILES)
        entry = f"{PLUGIN_SQL} # rebuild table"
        diff = f"diff --git a/{LIST} b/{LIST}\nnew file mode 100644\n--- /dev/null\n+++ b/{LIST}\n"
        self.assertEqual(baseline.added_lines(diff), [])
        added = baseline.added_lines(diff + f"@@ -0,0 +1 @@\n+{entry}\n")
        self.assertEqual(baseline.refused(added, None), [entry])
        self.assertEqual(baseline.refused(added, {entry}), [])

    def test_only_a_missing_base_in_actions_produces_a_note(self):
        for before in ([], [BASE]):
            for actions in (None, "", "1", "true"):
                with self.subTest(actions=actions, before=before):
                    code, text, _ = self.run_check([*before, baseline.GitError(1, "")], actions)
                    self.assertEqual(code, 0 if actions == "true" else 1)
                    self.assertEqual("NOTE" in text, actions == "true")
        for err in (
            baseline.GitError(1, "detail"),
            baseline.GitError(128, ""),
            OSError("detail"),
        ):
            code, text, _ = self.run_check([err], "true")
            self.assertEqual(code, 1)
            self.assertNotIn("detail", text)

    def test_readable_base_in_actions_names_new_files_and_statements_including_renames(
        self,
    ):
        diff = addition(CORE_SQL) + addition(PLUGIN_SQL, "c" * 40, "100755")
        code, text, calls = self.run_check(
            [
                BASE,
                BASE,
                diff,
                "CREATE TABLE t(id);",
                "UPDATE t SET id=2; DELETE FROM t;",
            ],
            "true",
        )
        self.assertEqual(code, 1)
        self.assertIn(f"FAIL: {PLUGIN_SQL}", text)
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
