"""Offer plain text for one release. Core owns validation, fallback and storage."""

from typing import Any

from crewhub_loops.hooks import hookimpl
from crewhub_loops.hooks.nudge_views import ReleaseReportComposition, ReleaseReportFacts

from .compose import compose


def register(ctx: Any) -> None:
    @hookimpl("compose_release_report")
    def compose_release_report(facts: ReleaseReportFacts) -> ReleaseReportComposition:
        report = compose(label=facts.label, day=facts.day, count=facts.count, members=facts.members)
        return ReleaseReportComposition(
            title=report.title,
            summary=report.summary,
            lines=report.lines,
            bullets=report.bullets,
            keys_only=report.keys_only,
        )

    ctx.hooks.register(compose_release_report)
