"""CL-970: five texts say that the list of what an agent can do is about Threads only. Another card in the list makes them untrue."""

from pathlib import Path

from crewhub_loops.api.agent_can import CARDS

ROOT = Path(__file__).resolve().parents[3]
THREADS = ["threads.read", "threads.write"]
NOT_IN_IT = "Threads only, for now: tickets and comments are not in it"
PLACES = {
    "docs/external-bot.md": "The list is about Threads only, for now",
    "docs/integrators/cli.md": NOT_IN_IT,
    "docs/integrators/read-model.md": NOT_IN_IT,
    "skills/crewhub-project-lead/SKILL.md": "(tickets, comments) is not in it",
    "clients/crewhub.py": NOT_IN_IT,
}


def untrue(cards: list[str]) -> list[str]:
    """The places that do not fit these cards: they say it while there is more, or no longer say it while there is not."""
    return [
        place
        for place, words in PLACES.items()
        if (words in (ROOT / place).read_text(encoding="utf-8")) != (cards == THREADS)
    ]


def test_the_five_texts_fit_the_list() -> None:
    cards = [card.id for card in CARDS]
    places = untrue(cards)
    assert not places, f"the list is {cards}: read again what these say about it: {places}"
    assert untrue([*cards, "reports.read"]) == list(PLACES)
