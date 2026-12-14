"""CL-647: every colon code the importer raises is on the export diff's word list, so the diff shows it as a word and not as a hash."""

import ast
import re
from pathlib import Path

from crewhub_loops.domain import export, inventory

CODE = re.compile(r"^[a-z][A-Za-z]*:[a-z_]+$")


def test_every_importer_problem_code_is_on_the_export_word_list() -> None:
    tree = ast.parse(Path(inventory.__file__).read_text())
    codes = {
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and CODE.match(n.value)
    }
    assert {
        "entry:unknown_field",
        "name:external",
        "rule:activated",
        "rule:manual_condition",
    } <= codes
    assert codes - export._DIFF_WORDS == set()
