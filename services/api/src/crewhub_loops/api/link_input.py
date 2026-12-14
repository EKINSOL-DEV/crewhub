"""Link targets on ticket create, resolved by the link registry (`links/`, PLAN §4)."""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.richtext import LinkTarget
from crewhub_loops.links.registry import Target
from crewhub_loops.links.service import LinksService


def resolve_links(svc: LinksService, targets: list[LinkTarget]) -> list[Target]:
    """Every link in the targets, deduplicated by (type, ref), in order.

    A `{text}` yields one link per match (a pasted paragraph may hold several); a `{type, ref}`
    yields one. Whatever does not resolve is skipped: a ticket is never refused because of a
    pasted reference, however long (`POST /api/tickets/{ref}/links` is the strict path:
    400 `no_link_type` / `validation_error`).
    """
    seen: set[tuple[str, str]] = set()
    out: list[Target] = []
    for target in targets:
        if target.text is not None:
            try:
                found = [Target(m.type, m.ref, m.url) for m in svc.detect(target.text)]
            except ApiError:  # over-long text: the ticket is still created, without this target
                found = []
        else:
            resolved = svc.try_resolve(target)
            found = [] if resolved is None else [resolved]
        for item in found:
            if (item.type, item.ref) not in seen:
                seen.add((item.type, item.ref))
                out.append(item)
    return out
