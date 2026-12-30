"""CL-966: `crewhub ticket comment-delete` and `crewhub attachment remove`. No network: a fake API answers what the server's route answers."""

from functools import cache
from typing import Any

import pytest

from test_ticket_attach_cli import cli


class FakeApi:
    def __init__(self, removed: str | None = "0", files: list[str] | None = None) -> None:
        self.removed, self.files, self.calls = removed, files, []  # type: ignore[var-annotated]

    def get_stream(self, path: str, timeout: float = 60.0, method: str = "GET") -> tuple[Any, Any]:
        self.calls.append((method, path))
        if self.files and path.endswith("=ask"):
            detail = {"field": "files", "files": self.files}
            raise cli().CliError("validation_error: files", 1, detail, 422)
        return self, self

    def request(self, method: str, path: str, *_: Any, **__: Any) -> None:
        self.calls.append((method, path))

    def getheader(self, name: str) -> str | None:
        assert name == "X-Crewhub-Files-Removed"
        return self.removed

    def close(self) -> None: ...


@cache
def parser() -> Any:
    return cli().build_parser()


@pytest.fixture(scope="module", autouse=True)
def _made_once() -> None:
    parser()


STAYS = (
    "Its text stays in the database, and its first 500 characters in the ticket's history. "
    "If it belongs to a question card, its words can still be read on the ticket."
)


def run(api: FakeApi, *words: str, json: bool = False) -> int:
    args = parser().parse_args(list(words))
    args.json = json
    return int(args.run(api, args))


@pytest.mark.parametrize(
    ("files", "said"),
    [(["a.txt"], "1 file: a.txt"), (["a.txt", "b\x1b.txt"], "2 files: a.txt, b.txt")],
)
def test_without_a_choice_it_says_what_there_is_and_that_nothing_happened(
    files: list[str], said: str
) -> None:
    with pytest.raises(cli().CliError) as refused:
        run(FakeApi(files=files), "ticket", "comment-delete", "cm_1")
    assert str(refused.value) == (
        f"This comment has {said}. Nothing was deleted. Say what happens to them: --files remove or --files keep."
    )


@pytest.mark.parametrize(
    ("choice", "removed", "code", "out", "err"),
    [
        ("remove", "2", 0, "The comment is deleted. 2 files are removed.\n", ""),
        ("remove", "0", 0, "The comment is deleted. No file was removed.\n", ""),
        ("keep", "0", 0, "The comment is deleted.\n", ""),
        ("remove", None, 1, "The comment is deleted.\n", "still on the ticket"),
    ],
)
def test_it_says_what_the_server_did(
    choice: str,
    removed: str | None,
    code: int,
    out: str,
    err: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = FakeApi(removed)
    assert run(api, "ticket", "comment-delete", "cm_1", "--files", choice) == code
    assert api.calls == [("DELETE", f"/api/comments/cm_1?files={choice}")]
    said = capsys.readouterr()
    assert said.out == f"{out}{STAYS}\n" and err in said.err and bool(said.err) == bool(err)


def test_one_file_and_the_file_of_a_deleted_comment(capsys: pytest.CaptureFixture[str]) -> None:
    api = FakeApi()
    assert run(api, "attachment", "remove", "at_1") == 0
    assert api.calls == [("DELETE", "/api/attachments/at_1")]
    assert capsys.readouterr().out == "at_1 is removed. Nobody can open it any more.\n"
    file = {"id": "at_1", "filename": "a.txt", "mime": "text/plain", "size": 3, "commentId": "cm_1"}
    gone = {"by": "Ada", "at": "2026-12-23T10:00:00.000Z"}
    assert cli().attachment_lines([{**file, "deletedComment": gone}]) == (
        "  at_1: a.txt (text/plain, 3 B). From a comment that Ada deleted on 2026-12-23."
    )
    assert cli().attachment_lines([file]).endswith(" in cm_1")


@pytest.mark.parametrize("removed", ["2", None])
def test_as_json_there_is_no_sentence(
    removed: str | None, capsys: pytest.CaptureFixture[str]
) -> None:
    run(FakeApi(removed), "ticket", "comment-delete", "cm_1", "--files", "keep", json=True)
    count = "null" if removed is None else removed
    assert capsys.readouterr().out == f'{{"deleted": "cm_1", "filesRemoved": {count}}}\n'


def test_an_erased_text_says_who_erased_it() -> None:
    """CL-967: a deleted comment, the comment with the answers of a card, and a question."""
    mark = {"by": "Ann", "at": "2026-12-23T10:00:00.000Z", "answers": False}
    gone = {"deletedAt": "2026-12-22T10:00:00.000Z", "body": None, "erased": mark}
    said = "The text of this comment was erased by Ann, 2026-12-23."
    assert cli().comment_text(gone) == said
    together = {"body": None, "erased": {**mark, "answers": True}}
    assert cli().comment_text(together) == f"{said} The other answers are on the card."
    question = {"position": 1, "question": "", "answer": None, "sent": True, "erased": mark}
    assert cli().grill_lines({"questions": [question]}) == [
        "1. This question and its answer were erased by Ann, 2026-12-23."
    ]
