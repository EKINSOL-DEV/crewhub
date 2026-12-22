"""Compose release report text from bounded display facts.

Core selects the release label and UTC day, normalises and redacts display strings before
truncation, and hands over only the first 50 members in their published order. Core owns the
feature checks, smoke exclusion, rich-text envelope, validation and single write. Only a
refusal of the full text as key-like allows the alternative list of ticket keys.
"""

from dataclasses import dataclass

SHOWN = 50


@dataclass(frozen=True)
class Report:
    title: str
    summary: str
    lines: tuple[str, ...]
    bullets: tuple[str, ...]
    keys_only: tuple[str, ...]


def compose(*, label: str, day: str, count: int, members: tuple[tuple[str, str], ...]) -> Report:
    """Each member is a pair of display strings, the ticket key and its title."""
    if len(members) != min(count, SHOWN):
        raise ValueError("The release member count and preview disagree")
    label = label[:80].rstrip()
    tickets = f"{count} ticket" if count == 1 else f"{count} tickets"
    lines: tuple[str, ...] = (f"Release {label} was published on {day} (UTC) with {tickets}.",)
    if count > SHOWN:
        lines += (f"And {count - SHOWN} more.",)
    shown = tuple((key[:40].rstrip(), title[:120].rstrip()) for key, title in members)
    return Report(
        title=f"Release {label}".rstrip(),
        summary=f"Release {label} published: {tickets}",
        lines=lines,
        bullets=tuple(f"{key} {title}" for key, title in shown),
        keys_only=tuple(key for key, _ in shown),
    )
