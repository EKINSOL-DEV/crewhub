"""The check that the web image gets every file the pages import (CL-968). Small made-up trees; no image is built.

Run with: python3 -m unittest discover -s scripts -p test_check_web_image.py
"""

import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_web_image", REPO / "scripts/check_web_image.py")
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)

DOCKERFILE = """FROM node AS build
WORKDIR /repo/apps/web
COPY apps/web/package*.json ./
RUN npm ci
COPY apps/web .
# a comment
COPY plugins /repo/plugins
{line}
RUN npm run build
FROM nginx
COPY --from=build /repo/apps/web/dist /html
{after}
"""
COPY = "COPY config/list.json /repo/config/list.json"
PAGE = "apps/web/src/a/page.ts"
IMPORT = 'import list from "../../../../config/list.json";\n'


class WebImageTests(unittest.TestCase):
    def tree(self, files, line="", after="", ignore="**/node_modules\n"):
        temp = tempfile.TemporaryDirectory(prefix="chl-web-image-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        base = {
            "infra/web.Dockerfile": DOCKERFILE.format(line=line, after=after),
            ".dockerignore": ignore,
            "config/list.json": "{}",
            "config/more/one.ts": "",
            "apps/web/tsconfig.app.json": '{"paths": {"@plugins/*": ["../../plugins/*"]}, "include": ["src"]}',
            "apps/web/src/main.ts": 'import "./a/other";\n',
            "apps/web/src/a/other.ts": "",
            "plugins/hello/web/index.tsx": 'import { Page } from "@crewhub/plugin-sdk";\n',
        }
        for name, text in (base | files).items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return root

    def run_on(self, root):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = checker.main(root)
        return rc, out.getvalue()

    def refused(self, root, *sentences):
        rc, said = self.run_on(root)
        self.assertEqual(rc, 1, said)
        for sentence in sentences:
            self.assertIn(sentence, said)

    def good(self, root):
        rc, said = self.run_on(root)
        self.assertEqual(rc, 0, said)

    def test_the_web_image_of_this_checkout_gets_every_file(self):
        """Red on d25a3b3d: a test of the pages imported config/models.json, and the image did not get it."""
        self.good(REPO)

    def test_a_file_that_is_not_copied_is_named_with_its_place_and_the_line_to_add(self):
        files = {"apps/web/src/a/page.test.tsx": "\n" + IMPORT}
        self.refused(self.tree(files), "config/list.json", "  apps/web/src/a/page.test.tsx:2\n", COPY)
        self.good(self.tree(files, COPY))

    def test_every_form_of_an_import_is_seen(self):
        up = "../../../../config"
        forms = {
            "import": f"import '{up}/list.json';",
            "import over lines": f'import {{\n  a,\n}} from "{up}/list.json";',
            "export": f'export * from "{up}/more/one";',
            "with its ending": f'import "{up}/more/one.ts";',
            "raw in a page": f'import raw from "{up}/list.json?raw";',
            "while running": f'const x = await import("{up}/list.json");',
            "a type": f'type X = typeof import("{up}/list.json");',
            "after a comment": f'/* why */ import "{up}/list.json"; // because',
            "glob": f'const x = import.meta.glob<{{ a: 1 }}>("{up}/*.json", {{ eager: true }});',
            "glob list": f'const x = import.meta.glob(["./*.ts", "{up}/more/*.ts"]);',
            "address": f'const x = new URL("{up}/list.json", import.meta.url);',
            "reference": f'/// <reference path="{up}/more/one.ts" />',
        }
        for name, text in forms.items():
            with self.subTest(name):
                self.refused(self.tree({PAGE: text}), "config")
                self.good(self.tree({PAGE: text}, "COPY config /repo/config"))
        others = {
            "a plugin": ("plugins/hello/web/page.tsx", 'import x from "../../../config/list.json";'),
            "a style": ("apps/web/src/a.css", '@import "../../../config/list.json";'),
            "a picture": ("apps/web/src/b.css", "a { background: url(../../../config/list.json); }"),
            "tsconfig": ("apps/web/tsconfig.node.json", '{"include": ["../../config/more/*"]}'),
        }
        for name, (path, text) in others.items():
            with self.subTest(name):
                self.refused(self.tree({path: text}), "config")
                self.good(self.tree({path: text}, "COPY config /repo/config"))

    def test_what_the_build_does_not_read_is_no_fault(self):
        for text in (
            '// import x from "../../../../config/list.json";',
            'const folder = new URL("../../../../config", import.meta.url);',
            'import React from "react";',
            'import x from "../../../../config/not-there.json";',
        ):
            with self.subTest(text):
                self.good(self.tree({PAGE: text}))
        raw = IMPORT.replace("list.json", "list.json?raw")
        self.good(self.tree({"apps/web/src/a/page.test.ts": raw}))

    def test_a_copy_counts_only_at_the_right_place_in_time_and_in_the_image(self):
        files = {PAGE: IMPORT}
        for name, line, after in (
            ("another place", "COPY config/list.json /repo/list.json", ""),
            ("another folder", "COPY config/list.json .", ""),
            ("another file", "COPY config/more /repo/config/more", ""),
            ("a comment", "# " + COPY, ""),
            ("after the build", "", COPY),
            ("from another stage", COPY.replace("COPY", "COPY --from=other"), ""),
        ):
            with self.subTest(name):
                self.refused(self.tree(files, line, after), "config/list.json")
        for line in (
            COPY,
            "COPY config/list.json /repo/config/",
            "COPY config/*.json /repo/config/",
            "COPY . /repo",
            "COPY --chown=1:1 config/list.json \\\n  /repo/config/list.json",
        ):
            with self.subTest(line):
                self.good(self.tree(files, line))

    def test_a_file_that_dockerignore_leaves_out_does_not_arrive(self):
        self.refused(self.tree({PAGE: IMPORT}, COPY, ignore="config\n"), "config/list.json")

    def test_dockerignore_is_asked_for_each_file_that_a_pattern_or_a_folder_reads(self):
        """An empty pattern is no error of the build: the image would come without the pages of the plugins, and be green."""
        glob = 'const x = import.meta.glob("@plugins/*/{}", {{ eager: true }});'
        files = {
            PAGE: glob.format("web/index.tsx"),
            "apps/web/src/i18n.ts": glob.format("i18n/en.json"),
            "plugins/hello/i18n/en.json": "{}",
        }
        self.good(self.tree(files))
        for ignore, lost in (
            ("plugins/*/web/index.tsx", "plugins/hello/web/index.tsx"),
            ("plugins/*/i18n", "plugins/hello/i18n/en.json"),
        ):
            with self.subTest(ignore):
                self.refused(self.tree(files, ignore=ignore + "\n"), f"does not bring {lost} into")
        folder = {"apps/web/tsconfig.node.json": '{"include": ["../../config/more"]}'}
        line = "COPY config /repo/config"
        self.good(self.tree(folder, line))
        self.refused(self.tree(folder, line, ignore="config/more/one.ts\n"), "config/more/one.ts")

    def test_the_file_that_is_meant_is_found_under_its_other_names(self):
        up = "../../../../config/more"
        for name, page, text, there in (
            ("a comment before the path", PAGE, f'import(/* why */ "{up}/one");', "one.ts"),
            ("behind the end of a comment", PAGE, f'/* why\n * so */ import "{up}/one";', "one.ts"),
            (".js names a .ts", PAGE, f'import "{up}/one.js";', "one.ts"),
            (".mjs names a .mts", PAGE, f'import "{up}/two.mjs";', "two.mts"),
            (".mts without its ending", PAGE, f'import "{up}/two";', "two.mts"),
            (".jsx without its ending", PAGE, f'import "{up}/three";', "three.jsx"),
            ("a page that is a .jsx", "apps/web/src/a/old.jsx", f'import "{up}/one";', "one.ts"),
        ):
            files = {page: text, "config/more/two.mts": "", "config/more/three.jsx": ""}
            with self.subTest(name):
                self.refused(self.tree(files), f"does not bring config/more/{there} into")
                self.good(self.tree(files, "COPY config /repo/config"))

    def test_another_file_with_the_same_name_does_not_stand_in(self):
        files = {PAGE: 'import "../../../../config/more/one";', "config/more/one.json": "{}"}
        line = "COPY config/more/one.json /repo/config/more/one.json"
        self.refused(self.tree(files, line), "does not bring config/more/one.ts into")

    def test_what_cannot_be_read_is_an_error(self):
        for line in ('COPY ["config", "/repo/config"]', "COPY $X /repo/config", "ADD config /repo/config"):
            with self.subTest(line):
                self.refused(self.tree({}, line), "cannot read the line")
        self.refused(self.tree({"infra/web.Dockerfile": "FROM node\n"}), "no line RUN npm run build")
        self.refused(self.tree({"apps/web/src/main.ts": "", "apps/web/tsconfig.app.json": "{}"}), "no import was found")


if __name__ == "__main__":
    unittest.main()
