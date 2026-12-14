"""CL-384: the admin group can become root anyway, so `/Applications` (root:admin 0775 on every Mac) may be an ANCESTOR of hostpath.py although the group can write there. Before this every `crewhub`
command refused with the app installed in /Applications. ONE exception, in one pure function that both loaders (clients/crewhub.py, clients/crewhub_host.py) carry word for word."""

import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LOADERS = ("clients/crewhub.py", "clients/crewhub_host.py")
COPIES = (*LOADERS, "clients/crewhub_skill.py")  # CL-385: the skill reader carries the third copy


def _function_source(relative: str) -> str:
    """The function's own lines, cut from the text (CL-466: parsing the three 6000-line clients files took 200 ms): from its `def` to the next line that starts at column 0."""
    lines = (ROOT / relative).read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("def ancestor_writable_ok("))
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i] and not lines[i][0].isspace()),
        len(lines),
    )
    return "\n".join(lines[start:end]).rstrip()


def test_applications_is_an_accepted_ancestor_on_macos_only_and_nothing_else_is_loosened() -> None:
    sources = [_function_source(path) for path in COPIES]
    assert sources[0] == sources[1] == sources[2] != "", (
        "the three copies are the same, word for word"
    )
    namespace: dict = {"stat": stat}
    exec(sources[0], namespace)  # noqa: S102 - the function under test, from the repository
    ok = namespace["ancestor_writable_ok"]
    # a faked stat: (path, mode, uid, gid, platform)
    assert (
        ok("/Applications", 0o40775, 0, 80, "darwin") is True
    )  # root:admin 0775 on a Mac: accepted
    assert ok("/Applications", 0o40775, 0, 80, "linux") is False  # not macOS
    assert ok("/Applications", 0o40775, 0, 20, "darwin") is False  # not group 80 (admin)
    assert ok("/Applications", 0o40777, 0, 80, "darwin") is False  # others can write too
    # nothing else is loosened: not another folder (also a prefix or a lookalike), not another owner
    for path in (
        "/Applications/Crewhub.app",
        "/Applications/",
        "/Users/x/Applications",
        "/Library",
        "/",
    ):
        assert ok(path, 0o40775, 0, 80, "darwin") is False, path
    assert ok("/Applications", 0o40775, 501, 80, "darwin") is False
    # as before: a folder nobody else can write, and a sticky one, are fine
    assert ok("/usr", 0o40755, 0, 0, "linux") is True and ok("/tmp", 0o41777, 0, 0, "linux") is True
    # both loaders use it for every ancestor, and the folder that HOLDS hostpath.py stays strict
    for path in LOADERS:
        text = (ROOT / path).read_text()
        assert (
            "if not ancestor_writable_ok(here, info.st_mode, info.st_uid, info.st_gid, sys.platform):"
            in text
        )
        assert "if stat.S_IMODE(info.st_mode) & 0o022:  # the folder that holds it" in text


class _Info:
    def __init__(self, mode: int, uid: int, gid: int) -> None:
        self.st_mode, self.st_uid, self.st_gid = mode, uid, gid


def test_skill_dir_problem_gives_applications_to_an_ancestor_only(monkeypatch) -> None:
    """CL-385: `crewhub_skill.dir_problem` (the skills folder inside the app bundle) with a faked stat."""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "crewhub_skill_cl385", ROOT / "clients/crewhub_skill.py"
    )
    assert spec is not None and spec.loader is not None
    skill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(skill)
    problem = skill.dir_problem
    uid = 501
    monkeypatch.setattr(sys, "platform", "darwin")
    admin = _Info(0o40775, 0, 80)
    assert problem(admin, uid, False, "/Applications") is None  # positive: an ancestor on a Mac
    assert problem(admin, uid, True, "/Applications") is not None  # the last folder never gets it
    assert (
        problem(admin, 0, True, "/Applications") is not None
    )  # also as root: the owner check passes, the rule still says no
    assert (
        problem(
            _Info(
                0o40775,
                0,
                20,
            ),
            uid,
            False,
            "/Applications",
        )
        is not None
    )  # gid not 80
    assert (
        problem(_Info(0o40777, 0, 80), uid, False, "/Applications") is not None
    )  # others can write
    assert problem(admin, uid, False, "/Applications/Crewhub.app") is not None  # exact path only
    assert problem(admin, uid, False, "/Library") is not None
    assert problem(_Info(0o40775, uid, 80), uid, False, "/Applications") is not None  # not root's
    monkeypatch.setattr(sys, "platform", "linux")
    assert problem(admin, uid, False, "/Applications") is not None  # not macOS
    # as before: a root-owned sticky ancestor is fine, a user-owned one and a plain 0755 root folder too
    assert problem(_Info(0o41777, 0, 0), uid, False, "/tmp") is None
    assert problem(_Info(0o41777, uid, 0), uid, False, "/x") is not None
    assert problem(_Info(0o40755, 0, 0), uid, False, "/usr") is None


def test_the_trust_step_judges_its_folders_with_the_same_code_as_the_skill_reader() -> None:
    """CL-401 (the outside review on #819): `domain/desktop_trust.py` carries `ancestor_writable_ok` and `dir_problem` copied from clients/crewhub_skill.py. The services are linted to 100 columns, so the text is wrapped
    differently: the CODE (the syntax tree without the docstrings) must be the same."""
    import ast

    def tree(relative: str, name: str) -> str:
        text = (ROOT / relative).read_text()
        node = next(
            n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == name
        )
        if (
            node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        ):
            node.body = node.body[1:]  # the docstring
        return ast.dump(node)

    for name in ("ancestor_writable_ok", "dir_problem"):
        mine = tree("services/api/src/crewhub_loops/domain/desktop_trust.py", name)
        assert mine == tree("clients/crewhub_skill.py", name) != "", name
