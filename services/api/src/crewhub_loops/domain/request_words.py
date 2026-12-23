"""CL-949: what a request that waits for the owner's click will change, in plain lines.

`delegations.bind` stores these lines with the request, and the card in the chat shows them. They
come from the server: from the content the request is bound to and from the rows of this moment.

THE RULE, for every card that is added here:

1. A sentence that says what happens never holds a text that an agent can choose. It holds only
   fixed words of this file, and forms with a limited set of signs: the slug of a project, the id of
   an agent, a ticket number, a number. A slug or an id always stands between quotation marks, a
   sign it cannot hold itself, so its words do not read along with the sentence. `_agent` and
   `_project` give those forms.
2. A chosen text (a name, a title, a description) stands on a line of its own, behind a fixed label,
   as plain text on one line, and is visibly shortened (`_chosen`). What was cut can be opened on
   the card (`Cut`).
3. What does not exist is said in fixed words, also behind "On" (`target_shown`): nothing of the
   request is repeated.

`test_request_words.py` puts a sentence in every field that can be chosen, and compares the lines.
"""

import json
import re
from typing import Any

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.repos import SCHEMES, Repo, branch_ok, release_target_of, repo_of
from crewhub_loops.domain.tx import Tx
from crewhub_loops.ids import PRINCIPAL_ID_RE, PROJECT_SLUG_RE
from crewhub_loops.textsafe import shown

Lines = list[tuple[str, str]]
CHOSEN_MAX = 40
# Signs that are letters or marks to Unicode and show nothing: `shown` leaves them, a card does not
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]"
)


class Cut(str):
    """A shortened text that keeps the whole one."""

    full: str


class Passing(str):
    """A line about something that comes and goes by itself, as an agent that runs. The card says
    it, and it does not count when the card is compared with a later moment."""


class NewLead(str):
    """A line that names the agent a request makes a lead. Its id is stored beside the line, where
    the removal of that agent finds it: never by the label or the text a person reads."""

    agent: str


def _chosen(value: object, line: str | None = None) -> str:
    """`line`: how the text reads on one line, when that is not the text itself."""
    text = str(value)
    said = shown(_BLANK.sub("?", text if line is None else line), CHOSEN_MAX)
    whole = "\n".join(shown(_BLANK.sub("?", part), len(part)) for part in text.splitlines())
    if said == whole:
        return said
    cut = Cut(said)
    cut.full = whole
    return cut


# the round brackets, and the signs of Unicode that look like them
_SQUARE = str.maketrans(
    dict.fromkeys("(\u207d\u208d\u2768\u276a\u27ee\u2985\u2e28\ufd3e\ufe35\ufe59\uff08\uff5f", "[")
    | dict.fromkeys(
        ")\u207e\u208e\u2769\u276b\u27ef\u2986\u2e29\ufd3f\ufe36\ufe5a\uff09\uff60", "]"
    )
)


def one_short_line(value: object) -> str:
    """A shown name that stands beside a fixed one, between round brackets inside a sentence of the
    card. Its own round brackets become square ones, so it ends where the sentence ends it."""
    return str(_chosen(value)).translate(_SQUARE)


def _agent(tx: Reader, value: object) -> str:
    found = tx.query_one("SELECT principal_id FROM agents WHERE principal_id = ?", (value,))
    if found is None or PRINCIPAL_ID_RE.fullmatch(str(found["principal_id"])) is None:
        return "an agent that does not exist"
    return f'"{found["principal_id"]}"'


def _project(row: Any) -> str:
    if row is None or PROJECT_SLUG_RE.fullmatch(str(row["slug"])) is None:
        return "a project that does not exist"
    return f'the project "{row["slug"]}"'


def _name(row: Any) -> Lines:
    return [] if row is None else [("Project name", _chosen(row["name"]))]


ALL_ALREADY = "It may manage ALL projects already."


def _manages(tx: Reader, agent: str) -> str:
    rows = tx.query(
        "SELECT r.project_id, p.slug FROM agent_rights r"
        " LEFT JOIN projects p ON p.id = r.project_id"
        " WHERE r.agent_id = ? AND r.revoked_at IS NULL AND r.\"right\" = 'project_admin'"
        " ORDER BY p.slug",
        (agent,),
    )
    if any(row["project_id"] is None for row in rows):
        return ALL_ALREADY
    if rows:
        slugs = ", ".join(f'"{row["slug"]}"' for row in rows)
        return f"It may manage {slugs}."
    return "It may manage no project."


def right_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    agent, project_id = _agent(tx, payload["agent_id"]), payload["project_id"]
    now = ("Now", _manages(tx, str(payload["agent_id"])))
    if project_id is None:
        every = f"{agent} may manage ALL projects: every project of now and every later one."
        if now[1] == ALL_ALREADY:
            every = f"Nothing: {agent} may manage ALL projects already."
        return [("Change", every), now]
    row = tx.query_one("SELECT slug, name FROM projects WHERE id = ?", (project_id,))
    change = f"{agent} may manage one project more: {_project(row)}."
    if now[1] == ALL_ALREADY:
        change = (
            f"{agent} may manage {_project(row)}. That adds nothing as long as it may manage all."
        )
    return [("Change", change), now, *_name(row)]


def _tickets(tx: Tx, project_id: str, agent: str) -> str:
    from crewhub_loops.domain.membership_handoff import open_tickets_of

    tickets, lead = open_tickets_of(tx, project_id, agent)
    if not tickets:
        return "At this moment: it has no open ticket there."
    many = len(tickets) != 1
    count = f"At this moment: {len(tickets)} open ticket{'s' if many else ''}"
    if lead is None:
        return f"{count} {'are' if many else 'is'} left without anyone assigned."
    to = f'"{lead}"' if PRINCIPAL_ID_RE.fullmatch(lead) else "the lead of the project"
    return f"{count} {'go' if many else 'goes'} to {to}."


def membership_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    agent = str(payload["name"])
    row = tx.query_one(
        "SELECT id, slug, name, lead_id, archived_at FROM projects WHERE slug = ?",
        (payload["slug"],),
    )
    member = row is not None and tx.query_one(
        "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?", (agent, row["id"])
    )
    now = ("Now", "It is a member." if member else "It is not a member.")
    if payload["member"]:
        return [("Change", f"Add {_agent(tx, agent)} to {_project(row)}."), now, *_name(row)]
    lines = [("Change", f"REMOVE {_agent(tx, agent)} from {_project(row)}."), now]
    if row is not None and member:
        lines.append(("Its work", _tickets(tx, str(row["id"]), agent)))
        if row["archived_at"] is not None:
            counts = "It is archived. The membership counts again as soon as the project is opened."
            lines.append(("The project", counts))
    if row is not None and row["lead_id"] == agent:
        lines.append(("What it stays", "It stays the lead of this project."))
    if row is not None and tx.query_one(
        "SELECT 1 FROM agent_rights WHERE agent_id = ? AND revoked_at IS NULL"
        " AND \"right\" = 'project_admin' AND (project_id IS NULL OR project_id = ?)",
        (agent, row["id"]),
    ):
        lines.append(("What stays", "It keeps its right to manage this project."))
    return [*lines, *_name(row)]


def _value(value: Any, feature: Any) -> str:
    if type(value) is bool and feature.type == "bool":
        return "on" if value else "off"
    if type(value) is int and feature.type == "int":
        return str(value)
    if value is None and feature.type == "int" and feature.nullable:
        return "never" if feature.key == "report_retention_days" else "no limit"
    if feature.type == "enum" and value in feature.options:
        return str(value)
    return "a value that this setting does not take"


def feature_lines(tx: Tx, payload: dict[str, Any]) -> Lines:
    from crewhub_loops.domain.features import REGISTRY, feature_value

    feature = REGISTRY.get(str(payload["key"]))
    row = tx.query_one("SELECT id, slug, name FROM projects WHERE slug = ?", (payload["slug"],))
    if feature is None:
        return [("Change", "A setting that does not exist."), *_name(row)]
    lines = [("Setting", f"{feature.label}, in {_project(row)}")]
    if row is not None:
        lines.append(("Now", _value(feature_value(tx, str(row["id"]), feature.key), feature)))
    return [*lines, ("Becomes", _value(payload["value"], feature)), *_name(row)]


NO_REPO = "a repository that does not exist"
LIVE = "Change the branch that is put live"


def _repo(tx: Reader, slug: str, repo_id: object) -> tuple[Any, Repo | None]:
    """The project, and its repository of that number (none when it is another project's)."""
    project = tx.query_one("SELECT id, slug, name FROM projects WHERE slug = ?", (slug,))
    row = tx.query_one(
        "SELECT r.* FROM project_repos r JOIN projects p ON p.id = r.project_id"
        " WHERE p.slug = ? AND r.id = ?",
        (slug, repo_id),
    )
    return project, None if row is None else repo_of(row)


def repo_lines(tx: Reader, payload: dict[str, Any]) -> Lines:
    project, repo = _repo(tx, str(payload["slug"]), payload["repo_id"])
    if repo is None:
        return [("Change", f"Change {NO_REPO}, in {_project(project)}."), *_name(project)]
    branch, scheme, place = (
        payload.get(field) for field in ("default_branch", "release_scheme", "position")
    )
    lines = [("Repository", _chosen(repo.full_name))]
    if branch is None or branch == repo.default_branch:
        change = "Change the settings of a repository, not its branch"
    else:
        change = LIVE if repo.is_release_target else "Change the branch of a repository"
        after = _chosen(branch) if branch_ok(str(branch)) else "a name that no branch can have"
        lines += [("From", _chosen(repo.default_branch)), ("To", after)]
    if not isinstance(scheme, dict):  # a dict is the mark of "not asked for"
        known = "none" if scheme is None else "a scheme that does not exist"
        lines.append(("Version numbers", str(scheme) if scheme in SCHEMES else known))
    if place is not None:
        lines.append(("Place in the list", str(int(place))))
    sentence = f"{change}, in {_project(project)}."
    if not repo.is_release_target:
        sentence += " Deploy does not use this repository."
    return [("Change", sentence), *lines, *_name(project)]


def target_lines(tx: Reader, payload: dict[str, Any]) -> Lines:
    project, repo = _repo(tx, str(payload["slug"]), payload["repo_id"])
    now = None if project is None else release_target_of(tx, str(project["id"]))
    lines = [("From repository", "none" if now is None else _chosen(now.full_name))]
    if now is not None:
        lines.append(("From branch", _chosen(now.default_branch)))
    if payload["repo_id"] is None:
        change = "Put no repository live any more"
        lines.append(("To repository", "none"))
    else:
        change = "Choose the repository that is put live"
        lines.append(("To repository", NO_REPO if repo is None else _chosen(repo.full_name)))
        if repo is not None:
            lines.append(("To branch", _chosen(repo.default_branch)))
    return [("Change", f"{change}, in {_project(project)}."), *lines, *_name(project)]


# A click on these counts only for what the card said: what is put live hangs on it.
EXACT = {"repos.patch": repo_lines, "repos.target": target_lines}
WORDS = {
    **EXACT,
    "rights.grant": right_lines,
    "membership.set": membership_lines,
    "features.set": feature_lines,
}


def target_shown(tx: Reader, action: str, target: str) -> str:
    """What the card shows behind "On". The click is checked with the stored target."""
    if action in ("features.set", "repos.target"):
        found = tx.query_one("SELECT 1 FROM projects WHERE slug = ?", (target,))
        return target if found else "a project that does not exist"
    if action == "repos.patch":
        found = tx.query_one(
            "SELECT p.slug FROM project_repos r JOIN projects p ON p.id = r.project_id"
            " WHERE r.id = ?",
            (target,),
        )
        return str(found["slug"]) if found else NO_REPO
    if action in WORDS:
        found = tx.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (target,))
        return target if found else "an agent that does not exist"
    return target


def as_json(lines: Lines) -> str:
    said = [
        {"name": n, "value": v, **({"full": v.full} if isinstance(v, Cut) else {})}
        | ({"agent": v.agent} if isinstance(v, NewLead) else {})
        | ({"passing": True} if isinstance(v, Passing) else {})
        for n, v in lines
    ]
    return json.dumps(said, separators=(",", ":"))


def exactly_shown(facts: dict[str, str]) -> bool:
    """Whether the card shows the names that are agreed to, sign for sign: the whole
    text, that opens where the card cuts it. A name that holds a sign that cannot be printed (`?`,
    which no branch can hold) or a letter that can look like another one is not."""
    if not facts.get("Change", "").startswith((LIVE, "Choose the repository")):
        return True
    said = [facts.get(k, "") for k in ("Repository", "To", "To repository", "To branch")]
    return all(v.isascii() and "?" not in v for v in said)
