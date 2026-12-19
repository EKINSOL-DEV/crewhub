"""CL-859 W3a: the published shapes of the decision hooks' views (`views` of docs/plugin-api/hook-api.json)."""

import dataclasses
import typing
from typing import Literal

from crewhub_loops.hooks import nudge_views as nv


def test_every_view_class_of_the_module_is_published():
    """A dataclass or answer base added to the module and forgotten in `VIEW_CLASSES` would be unguarded."""
    defined = {
        c.__name__
        for c in vars(nv).values()
        if isinstance(c, type) and c.__module__ == nv.__name__ and dataclasses.is_dataclass(c)
    }
    assert defined == {c.__name__ for c in nv.VIEW_CLASSES} == set(nv.describe_views())
    assert nv.PLUGIN_BUILT <= defined


def test_the_two_w3_additions_are_optional_fields_of_core_built_views():
    views = nv.describe_views()
    assert views["PlannedCandidate"]["fields"]["last_notice_at"] == {
        "type": "str | None",
        "required": False,
    }
    assert views["NoticeMember"]["fields"]["recipient"] == {"type": "str", "required": False}
    assert views["PlannedCandidate"]["built_by"] == views["NoticeMember"]["built_by"] == "core"


def test_a_type_is_one_text_however_it_is_spelled():
    same = (str | None, typing.Optional[str], typing.Union[None, str])  # noqa: UP007, UP045
    assert len({nv.type_text(t) for t in same}) == 1
    assert nv.type_text(Literal["b", "a"]) == nv.type_text(Literal["a", "b"])
    assert nv.type_text(tuple[str, ...]) == "tuple[str, ...]"
    assert nv.type_text(str) != nv.type_text(int)
