"""CL-624 step 2: THE text rule of a ticket comment, body and title (`agent_validation.text_key_like`: seven fixed patterns (our own token
prefixes, the six vendor families, a JWT) and a PIECE of 32+ mixed letters and digits that is not hexadecimal) and its redactor, built from the
same parts. The AUTOMATIC writers redact what they COPY before they write (`agent_validation.redact_copied`): the grill summary, the release
carrier, the automation comments and question card, a plugin's comment. A stored text that looks like a key is written as `[redacted]`; a git
sha is kept. The redactor never makes a text longer (the coordinator, outside review r2/r3 P1s): a match of 10 or more becomes `[redacted]`, a shorter
one an ASCII marker of its own length (`[***]`). In memory; every shaped value is invented and spelled in pieces (no key-shaped text in this file)."""

from base64 import urlsafe_b64encode
from pathlib import Path

from crewhub_loops.api.bus import Bus
from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES
from crewhub_loops.domain import automation_run, grill, releases
from crewhub_loops.domain import automations as rules
from crewhub_loops.domain.agent_validation import (
    _redact,
    key_like,
    redact_copied,
    redact_text_key_like,
    text_key_like,
)
from crewhub_loops.domain.features import RELEASES
from crewhub_loops.domain.projects import create_project
from crewhub_loops.domain.tickets import create_ticket
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins.loader import read_manifest
from crewhub_loops.richtext.profiles import TICKET
from crewhub_loops.richtext.sanitize import _json_bytes
from crewhub_loops.timeutil import now_iso
from owner_id import OWNER_ID
from sdk2_context import clicked, opened_sdk2_context
from test_report_system import _world

HEX = "0123456789abcdef"
SHA40 = HEX * 2 + "01234567"  # a git commit sha
SHA256 = HEX * 4
OWN = [prefix + "abcdefgh12" for prefix in TOKEN_PREFIXES.values()]  # our own four prefixes
VENDOR = [
    "sk" + "-abcdefghij0123456789",  # rule change (c): this rule's sk- asks 20 or more
    "gh" + "p_abcdefgh12",
    "git" + "hub_pat_abc",
    "lin" + "_api_abc",
    "xo" + "xb-123",
    "AK" + "IA" + "A" * 12,
]
BASE62 = ("xY7" * 14)[:40]  # ONE piece of 40 mixed letters and digits, not hexadecimal
# an invented JWT: three made-up base64url parts ({"fake":1}, {"not":"real"}, "not-a-signature")
JWT = ".".join(
    urlsafe_b64encode(part).decode("ascii").rstrip("=")
    for part in (b'{"fake":1}', b'{"not":"real"}', b"not-a-signature")
)
HEX65 = HEX * 4 + "0"  # 65 hexadecimal, mixed: longer than any hash the rule lets through
MIXED32 = ("xY7" * 11)[:32]  # exactly 32, mixed, not hexadecimal
# the SHORTEST match of each family under 10 characters: they get a marker of their own length
SHORT = ["gh" + "p_x", "xo" + "xb-", "lin" + "_api_", "xo" + "xb-123"]
SHAPED = [*OWN, *VENDOR, *SHORT, BASE62, JWT, HEX65, MIXED32]
PLAIN = [
    "123e4567-e89b-12d3-a456-426614174000",  # a UUID
    "state-20261112-073823-pre-e38bfe28",  # a dated name
    "-home-user-Work-project-worktrees-dev-5",  # a path piece
    "project-20261112-release-preparation",  # a long slug with a date
    "sha256-" + SHA256,
    "commit_" + SHA40,
    SHA40,
    SHA256,
    "a plain sentence",
    "ab12" * 7,  # 28: too short to be judged
    "abcdefghijklmnopqrstuvwxyzABCDEF",  # exactly 32 letters: not mixed
    "0123456789" * 3 + "01",  # exactly 32 digits: not mixed
    ("xY7" * 11)[:31],  # 31, mixed: shorter than a piece the rule judges
    "sk" + "-planning",  # rule change (c): sk- + 8, a hyphenated name
    "sk" + "-abcdefgh12",  # rule change (c): sk- + 10 (was refused)
    "task-management",  # the prefix inside a word
    "https://docs.example.com/document/d/"
    + BASE62
    + "/edit",  # rule change (a): a long id in a URL's path
    "https://" + BASE62 + ".example.com:8443/x",  # (a): ... in its host
    "sha512-" + "Ab0+/" * 17 + "c==",  # rule change (b): an integrity line (86 + ==)
    "sha384-" + "Ab0+/xY7" * 8,  # (b): 64
    "sha256-" + "Ab0+/xY7" * 5 + "Ab0=",  # (b): 43 + =
    "registry.example.com/app@sha256:" + SHA256,  # a container image digest
]
LONG_SLUG = "abcdefghijklmnopqrstuvwxyz0123456"  # 33: one piece, mixed, not hex: a slug the slug rule allows


def _marker(shaped: str) -> str:
    return "[redacted]" if len(shaped) >= 10 else "[" + "*" * (len(shaped) - 2) + "]"


def test_the_rule_refuses_the_eleven_patterns_and_a_secret_piece_and_lets_everyday_ids_through() -> (
    None
):
    assert len(OWN) == 4 and len(VENDOR) == 6
    for shaped in SHAPED:
        text = f"see {shaped} here"
        assert text_key_like(text), shaped
        assert redact_text_key_like(text) == f"see {_marker(shaped)} here", shaped
    for plain in PLAIN:
        text = f"see {plain} here"
        assert not text_key_like(text), plain
        assert redact_text_key_like(text) == text, plain
    assert key_like(SHA40) and key_like(SHA256)  # reports and DMs keep their own, stricter rule
    assert redact_copied is redact_text_key_like  # the automatic writers use THIS redactor


def test_the_rule_and_its_redactor_judge_every_case_alike() -> None:
    """The coordinator: what the rule refuses is redacted; what it lets through stays as written; and a redacted text is never refused."""
    mixed = [
        f"{SHA40} and {OWN[0]}",
        f"{VENDOR[0]}{BASE62}",
        f"x-{BASE62}-y",
        f"{JWT}.{SHA40}",
        LONG_SLUG,
    ]
    for case in [*SHAPED, *PLAIN, *mixed, *ADVERSARIAL]:
        text = f"before {case} after"
        redacted = redact_text_key_like(text)
        assert text_key_like(text) is (redacted != text), case
        assert not text_key_like(redacted), case
    assert redact_text_key_like(f"x-{BASE62}-y") == "x-[redacted]-y"  # the PIECE only


# The coordinator: a match right next to another match, a marker next to text that could complete a pattern, matches across lines, and text the
# redactor's own output could be mistaken for
ADVERSARIAL = [
    "".join(SHORT),  # matches back to back: the first vendor run takes the rest
    ".".join(SHORT * 3),
    " ".join(SHORT * 30),
    SHORT[0] + "\n" + SHORT[1] + "\r\n\t" + SHORT[2] + "\u2028" + JWT,
    "[***]"
    + SHORT[0]
    + "[redacted]"
    + SHORT[1]
    + "[******]",  # markers already in the text, next to matches
    "a" + SHORT[0],  # inside a word: not a match, kept
    OWN[0] + SHORT[0] + BASE62,  # our own token followed by a vendor shape and a piece in one run
    "x" + OWN[1],  # our own token inside a word
    "s" + "k-" + "abc" + OWN[2],  # a vendor run that holds our own token
    JWT + OWN[0],  # a JWT whose last part runs into our own token
    "ey" + "Jabcd.efgh." + SHORT[1] + "ijkl",  # a JWT shape whose middle holds a vendor prefix
    BASE62 + "-" + SHORT[0] + "_" + BASE62,
    BASE62 + SHORT[0],  # a piece that swallows the letters of a prefix
    "é" + SHORT[1] + "ü" + BASE62 + "ß",  # accented letters on both sides
    HEX65 + "." + SHA40,
    # rule change: URL shapes (a) and integrity lines (b) next to what is still refused
    "https://"
    + BASE62
    + "@docs.example.com/"
    + BASE62
    + "?t="
    + BASE62
    + "#"
    + BASE62,  # userinfo, query, fragment refused
    "https://h.example.com/a/"
    + OWN[0]
    + "/"
    + VENDOR[1]
    + "/"
    + JWT
    + "/"
    + BASE62,  # fixed patterns in a path
    "(https://h.example.com/" + BASE62 + ")" + BASE62,  # ) ends the URL: what follows is plain text
    "ey"
    + "Jabcd.efgh.https://h.example.com/"
    + BASE62,  # a JWT whose last part swallows the scheme
    "x-https://h.example.com/" + BASE62,  # the scheme after a - is not a URL
    "[redacted]https://h.example.com/" + BASE62,  # a marker before the scheme: still a URL
    "https://h.example.com/[***]"
    + BASE62
    + "[redacted]/"
    + BASE62,  # markers inside a path do not end it
    "sha512-"
    + "Ab0+/" * 17
    + "c=="
    + BASE62,  # an integrity line glued to a piece: not an integrity line
    "sha512-" + BASE62 + "==",  # another length after the prefix: judged as text
    # Outside review r1 P3-b: a vendor shape inside a 64-character sha384 body: pass one replaces it, the exemption falls away, pass two the rest
    "sha384-" + "AK" + "IA" + "A" * 12 + "/" + "xY7" * 15 + "ab",
]


def test_the_redactor_never_lengthens_keeps_whitespace_and_is_idempotent() -> None:
    """The coordinator (outside review r2/r3 P1s): over every case, the redacted text is never longer in characters or in UTF-8 bytes, keeps every run of
    whitespace (so the line structure), and redacting it again changes nothing."""
    import re

    for case in [*SHAPED, *PLAIN, *ADVERSARIAL]:
        for text in (case, f"é {case} ü", f"{case}\n{case}"):
            once = redact_text_key_like(text)
            assert len(once) <= len(text) and len(once.encode()) <= len(text.encode()), text
            assert re.findall(r"\s+", once) == re.findall(r"\s+", text), text
            assert redact_text_key_like(once) == once, text
            assert _redact(text)[1] <= 2, text  # the bound (and its all-* net) is never reached


def _person(db) -> None:  # type: ignore[no-untyped-def]
    with db.write() as conn:
        conn.execute(
            f"INSERT INTO principals (id, kind, display_name, created_at) VALUES ('{OWNER_ID}', 'user', 'N', ?)",
            (now_iso(),),
        )
        conn.execute(
            f"INSERT INTO users (principal_id, role, updated_at) VALUES ('{OWNER_ID}', 'admin', ?)",
            (now_iso(),),
        )


def _open_ticket(db, number: int) -> tuple[str, str]:  # type: ignore[no-untyped-def]
    """An open ticket made by the person through the product's `create_ticket`: (key, id)."""
    row = create_ticket(db, None, actor_id=OWNER_ID, project="demo", title=f"Open one {number}")
    return str(row["key"]), str(row["id"])


def test_a_grill_round_is_sent_with_a_stored_key_shape_redacted_and_a_sha_kept() -> None:
    db = _world()
    _person(db)
    key, _ = _open_ticket(db, 1)
    shaped = OWN[0]
    grill.post_questions(
        db, None, key, actor_id="lead", questions=[f"Use {shaped}?", f"Commit {SHA40}?"]
    )
    grill.answer(db, None, key, 1, actor_id=OWNER_ID, text=f"yes {VENDOR[0]}")
    state = grill.answer(
        db, None, key, 2, actor_id=OWNER_ID, text="yes"
    )  # the last one sends the round
    assert state["unsent"] == 0
    summary = db.query_one(
        f"SELECT body_text FROM comments WHERE author_id = '{OWNER_ID}' AND body_text LIKE 'Answers to%'"
    )
    assert summary is not None
    text = str(summary["body_text"])
    assert "[redacted]" in text and SHA40 in text
    assert shaped not in text and VENDOR[0] not in text


def _carrier(slug: str, public_url: str):  # type: ignore[no-untyped-def]
    """A release made by the product's `create_release` (two Done members: a key-shaped title and a sha), in a project of `slug`, with an
    invented key-shaped version and title: the carrier ticket's row."""
    db = _world()
    _person(db)  # Only a person can draft a release. The lead receives its ticket.
    if slug != "demo":
        create_project(db, slug=slug, key="LS", name="Long", lead_id="lead")
    project = db.query_one("SELECT id FROM projects WHERE slug = ?", (slug,))
    assert project is not None
    now = now_iso()
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_features (project_id, key, value, revision, updated_at, updated_by)"
            " VALUES (?, ?, 'true', 1, ?, 'lead')",
            (project["id"], RELEASES, now),
        )
        for number, title in ((2, f"Bug {BASE62} found"), (3, f"Bump {SHA40}")):
            conn.execute(
                "INSERT INTO tickets (id, key, project_id, number, title, kind, status, created_by, created_at, updated_at,"
                " status_changed_at) VALUES (?, ?, ?, ?, ?, 'task', 'done', 'lead', ?, ?, ?)",
                (f"tk_{number}", f"X-{number}", project["id"], number, title, now, now, now),
            )
    made = releases.create_release(
        db, None, slug, actor_id=OWNER_ID, snapshot=[("tk_2", 1), ("tk_3", 1)],
        title=f"Ship {VENDOR[1]}", version="xY7" * 12, public_url=public_url,
    )  # fmt: skip
    return db.query_one(
        "SELECT title, body_text FROM tickets WHERE id = ?", (made["ticket_id"],)
    ), made


def test_a_release_is_made_with_its_copied_texts_redacted_and_its_link_kept_or_left_out() -> None:
    carrier, made = _carrier("demo", "https://crewhub.example")
    assert carrier is not None
    title, body = str(carrier["title"]), str(carrier["body_text"])
    assert title.startswith(
        "Release [redacted]: Ship [redacted]"
    )  # the version (outside review r1 P2) and the title
    assert "xY7" * 12 not in title and VENDOR[1] not in title
    assert (
        body.splitlines()[0] == f"Release: https://crewhub.example/p/demo/releases/{made['id']}"
    )  # byte for byte
    assert "Bug [redacted] found" in body and BASE62 not in body and SHA40 in body
    # rule change (a): a slug or a host label of one long mixed piece is in the URL's path or host: the link is KEPT byte for byte
    for slug, base in (
        (LONG_SLUG, "https://crewhub.example"),
        ("demo", f"https://{LONG_SLUG}.example"),
    ):
        carrier, made = _carrier(slug, base)
        assert carrier is not None
        assert (
            str(carrier["body_text"]).splitlines()[0]
            == f"Release: {base}/p/{slug}/releases/{made['id']}"
        )
    # The coordinator B1: a link the rule still refuses (a vendor shape in its path: fixed patterns apply everywhere) is left out, with the label
    # Outside review r1: a secret piece in the link's QUERY (a base URL that carries one) is still judged: the link is left out
    carrier, _ = _carrier("demo", f"https://crewhub.example/?t={BASE62}")
    assert carrier is not None
    assert (
        str(carrier["body_text"])
        .splitlines()[0]
        .startswith("Release [redacted] (its link is left out")
    )
    assert BASE62 not in str(carrier["body_text"])
    vendor_slug = "sk" + "-abcdefghijklmnopqrstu"
    carrier, _ = _carrier(vendor_slug, "https://crewhub.example")
    assert carrier is not None
    lines = str(carrier["body_text"]).splitlines()
    assert lines[0] == "Release [redacted] (its link is left out: open it from the Releases tab)"
    assert vendor_slug not in str(carrier["body_text"])


def test_an_automation_run_with_a_key_shaped_rule_text_does_not_fail_and_writes_it_redacted() -> (
    None
):
    db = _world()
    _person(db)
    _, ticket_id = _open_ticket(db, 4)
    rule = rules.RuleView("au_1", f"Rule {OWN[1]}", 0, {"type": "created"}, {}, (), False)
    with write_tx(db) as tx:
        project = tx.query_one("SELECT * FROM projects WHERE slug = 'demo'")
        asked = automation_run._apply_ask(
            tx, rule, {"type": "ask", "agent": "lead", "instruction": f"Check {VENDOR[2]} at {SHA40}"},
            ticket_id, project,  # type: ignore[arg-type]
        )  # fmt: skip
        person = automation_run._apply_ask_person(
            tx, rule, {"type": "ask_person", "person": OWNER_ID, "question": f"Is {VENDOR[3]} yours?"},
            ticket_id,
        )  # fmt: skip
    assert asked["ok"] is True and person["ok"] is True, (asked, person)  # the run does not fail
    said = " ".join(
        str(r["body_text"])
        for r in db.query("SELECT body_text FROM comments WHERE ticket_id = ?", (ticket_id,))
    )
    card = str(
        db.query_one("SELECT text FROM ticket_progress WHERE ticket_id = ?", (ticket_id,))["text"]
    )  # type: ignore[index]
    for shaped in (OWN[1], VENDOR[2], VENDOR[3]):
        assert shaped not in said + card, shaped
    assert "[redacted]" in said and "[redacted]" in card and SHA40 in said


def test_a_plugin_comment_that_copies_a_key_shaped_greeting_is_written_redacted() -> None:
    db = _world()
    _person(db)
    key, _ = _open_ticket(db, 5)
    project = db.query_one("SELECT project_id FROM tickets WHERE key = ?", (key,))["project_id"]
    folder = Path(__file__).resolve().parents[3] / "plugins" / "hello"
    ctx = opened_sdk2_context(read_manifest(folder), db, Bus())
    with clicked("hello", "lead", project):
        row = ctx.comment(
            key, actor_id="lead", text=f"Hello from the hello plugin: {VENDOR[4]} {SHA40}"
        )
    text = str(row["body_text"])
    assert "[******]" in text and VENDOR[4] not in text and SHA40 in text

    # Outside review r2/r3 P1: a text EXACTLY at both of the sanitiser's limits (200,000 characters; 262,144 bytes of the serialised document, with
    # accented letters of two bytes) that starts with many short matches is still written, at most as long in both
    def doc_bytes(text: str) -> int:  # the document ctx.comment builds
        doc = {
            "type": "doc",
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}],
        }
        return _json_bytes(doc)

    head = " ".join(SHORT * 50) + " "
    accents = TICKET.max_bytes - doc_bytes(head) - (TICKET.max_text - len(head))
    at_limit = head + "é" * accents + "a" * (TICKET.max_text - len(head) - accents)
    assert len(at_limit) == TICKET.max_text and doc_bytes(at_limit) == TICKET.max_bytes
    with clicked("hello", "lead", project):
        row = ctx.comment(key, actor_id="lead", text=at_limit)
    stored = str(row["body_text"])
    assert (
        stored.startswith(" ".join(_marker(x) for x in SHORT * 50) + " é")
        and SHORT[2] not in stored
    )
    assert len(stored) <= TICKET.max_text and doc_bytes(stored) <= TICKET.max_bytes


def test_a_grill_question_of_short_matches_and_a_blank_line_keeps_its_lines() -> None:
    """Outside review r3 P1: a question of 100 SEPARATE short matches, a line of 500 spaces and a letter: every match is a marker of its own length
    (a `[redacted]` for each would make it longer), and the summary still holds the letter's line."""
    db = _world()
    _person(db)
    key, _ = _open_ticket(db, 6)
    question = (SHORT[1] + " ") * 100 + "\n" + " " * 500 + "z"
    grill.post_questions(db, None, key, actor_id="lead", questions=[question])
    grill.answer(db, None, key, 1, actor_id=OWNER_ID, text="no")
    summary = db.query_one(
        f"SELECT body_text FROM comments WHERE author_id = '{OWNER_ID}' AND body_text LIKE 'Answers to%'"
    )
    assert summary is not None
    text = str(summary["body_text"])
    assert "z" in text.splitlines() and SHORT[1] not in text
    marked = next(line for line in text.splitlines() if line.startswith("1. "))
    assert len(marked) <= len(
        "1. " + question.splitlines()[0]
    )  # never longer than what was written
    assert text.count("[***]") == 100


def test_rule_change_document_links_pass_and_the_query_fragment_and_userinfo_are_still_judged() -> (
    None
):
    """The coordinator's rule change (a), with 2,000 invented document links (a 44-character id of letters, digits, - and _ in the PATH,
    a fixed seed): every one passes and the redactor leaves it unchanged. The same kind of id in the query, the fragment or the userinfo is
    still refused when it holds a secret piece, and the redactor replaces exactly that piece."""
    import random

    rnd = random.Random(624)
    chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    links = [
        "https://docs.example.com/document/d/"
        + "".join(rnd.choice(chars) for _ in range(44))
        + "/edit"
        for _ in range(2000)
    ]
    assert not any(text_key_like(link) for link in links)
    assert all(redact_text_key_like(link) == link for link in links)
    for before, after in (
        ("https://docs.example.com/view?token=", ""),
        ("https://docs.example.com/view#", ""),
        ("https://", "@docs.example.com/x"),
    ):
        text = before + BASE62 + after
        assert text_key_like(text), text
        assert redact_text_key_like(text) == before + "[redacted]" + after


def test_rule_change_fixed_patterns_apply_in_a_path_integrity_lines_pass_and_sk_asks_twenty() -> (
    None
):
    """(a) the fixed patterns still apply inside a URL's path; (b) an integrity line passes, another length after the prefix is judged as
    before; (c) this rule's sk- asks 20 or more, while key_like (reports, DMs) keeps 8; (d) a 32-character base32 hash stays refused."""
    for fixed in (OWN[0], VENDOR[1], JWT, "sk" + "-abcdefghij0123456789"):
        assert text_key_like(f"https://h.example.com/a/{fixed}/b"), fixed
    for line in (
        "sha512-" + "Ab0+/" * 17 + "c==",
        "sha384-" + "Ab0+/xY7" * 8,
        "sha256-" + "Ab0+/xY7" * 5 + "Ab0=",
    ):
        assert not text_key_like(line) and redact_text_key_like(line) == line, line
    assert text_key_like(
        "sha512-" + BASE62 + "=="
    )  # another length: judged as any text (a secret piece)
    assert not text_key_like("sk" + "-abcdefgh") and text_key_like("sk" + "-abcdefghij0123456789")
    assert key_like("sk" + "-abcdefgh")  # key_like keeps 8
    assert text_key_like("0123456789abcdfghijklmnpqrsvwxyz")  # a base32 store hash of 32
    # Outside review r1 P3-b: breaking an integrity line takes its exemption away, so the rest is judged on the second pass
    assert _redact("sha384-" + "AK" + "IA" + "A" * 12 + "/" + "xY7" * 15 + "ab") == (
        "sha384-[redacted]/[redacted]",
        2,
    )
