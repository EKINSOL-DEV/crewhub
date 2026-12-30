"""CL-859 W3a: the published shapes of the decision hooks' views (`views` of docs/plugin-api/hook-api.json)."""

import dataclasses
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import pytest

from crewhub_loops.hooks import nudge_views as nv
from crewhub_loops.hooks.specs import SPECS


def test_every_view_class_of_the_module_is_published():
    """A dataclass added to the module and forgotten in `VIEW_CLASSES` would be unguarded."""
    defined = {
        c.__name__
        for c in vars(nv).values()
        if isinstance(c, type) and c.__module__ == nv.__name__ and dataclasses.is_dataclass(c)
    }
    assert defined == {c.__name__ for c in nv.VIEW_CLASSES} == set(nv.describe_views())


def _reachable(cls: type, found: set[type]) -> None:
    if cls in found:
        return
    found.add(cls)
    for sub in cls.__subclasses__():
        _reachable(sub, found)
    if dataclasses.is_dataclass(cls):
        for hint in typing.get_type_hints(cls).values():
            refs: set[type] = set()
            nv.type_text(hint, refs)
            for ref in refs:
                if ref.__module__ == nv.__name__:
                    _reachable(ref, found)


def test_the_plugin_built_views_are_what_the_decision_specs_imply():
    """PLUGIN_BUILT is a hand-kept list; here it is derived: the results of the decision specs, their subclasses and every
    view reachable through their field types. A forgotten answer class would be published as core-built."""
    found: set[type] = set()
    for spec in SPECS:
        if spec.name in nv.DECISION_HOOKS:
            _reachable(spec.result, found)
    derived = {c.__name__ for c in found if dataclasses.is_dataclass(c)}
    assert derived == set(nv.PLUGIN_BUILT)
    views = nv.describe_views()
    assert all(views[name]["kw_only"] for name in derived)  # an answer is built by keyword only
    assert all(v["built_by"] == "plugin" for n, v in views.items() if n in derived)


def test_the_additions_are_optional_fields_of_core_built_views():
    views = nv.describe_views()
    assert views["PlannedCandidate"]["fields"]["last_notice_at"] == {
        "type": "str | None",
        "required": False,
    }
    assert views["NoticeMember"]["fields"]["recipient"] == {"type": "str | None", "required": False}
    assert views["ComposedGroup"]["order"] == ["recipient", "ticket_keys", "text"]
    assert views["Deny"]["base"] == "DeliveryAnswer"
    assert views["PlannedCandidate"]["built_by"] == views["NoticeMember"]["built_by"] == "core"


def test_a_type_is_one_text_however_it_is_spelled():
    same = (str | None, typing.Optional[str], typing.Union[None, str])  # noqa: UP007, UP045
    assert len({nv.type_text(t) for t in same}) == 1
    assert nv.type_text(Literal["b", "a"]) == nv.type_text(Literal["a", "b"])
    assert nv.type_text(typing.List[str]) == nv.type_text(list[str]) == "list[str]"  # noqa: UP006
    assert nv.type_text(tuple[str, ...]) == "tuple[str, ...]"
    assert nv.type_text(Callable[[int], str]) == "Callable[[int], str]"


def test_two_different_types_are_two_texts():
    pairs = (
        (str, int),
        (list[str], list[int]),
        (dict[str, int], dict[str, str]),
        (tuple[list[int], ...], tuple[list[str], ...]),
        (frozenset[str], frozenset[int]),
        (type[int], type[str]),
    )
    assert all(nv.type_text(a) != nv.type_text(b) for a, b in pairs)


type _Reason = str
type _Loop = list[_Loop]


def test_a_type_alias_is_resolved_and_a_cycle_is_refused():
    assert nv.type_text(_Reason) == "str"
    assert nv.type_text(list[_Reason]) == "list[str]"
    with pytest.raises(TypeError):
        nv.type_text(_Loop)


@dataclass(frozen=True)
class _Outside:
    x: int


@dataclass(frozen=True)
class _Holder:
    outside: _Outside


def test_a_view_that_refers_to_a_dataclass_outside_the_list_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(nv, "VIEW_CLASSES", (_Holder,))
    with pytest.raises(TypeError):
        nv.describe_views()


@dataclass(frozen=True)
class _MixedKw:
    a: str
    b: str = dataclasses.field(default="", kw_only=True)


def test_a_field_that_is_keyword_only_unlike_its_class_is_an_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(nv, "VIEW_CLASSES", (_MixedKw,))
    with pytest.raises(TypeError):
        nv.describe_views()


type _Generic[T] = tuple[T, ...]
type _Recursive[T] = tuple[_Recursive[T], ...]
type _Forward = tuple["_Holder", ...]


@dataclass(frozen=True)
class _Box[T]:
    value: T


@pytest.mark.parametrize(
    "hint",
    [_Generic, _Generic[str], _Recursive[int], Literal[_Reason], _Box[str], _Forward],
)
def test_incomplete_type_descriptions_are_refused(hint):
    with pytest.raises(TypeError):
        nv.type_text(hint)


def test_empty_tuple_and_abstract_set_have_distinct_shapes():
    from collections.abc import Set

    assert nv.type_text(tuple) == nv.type_text(typing.Tuple) == "tuple"  # noqa: UP006
    assert nv.type_text(tuple[()]) == nv.type_text(typing.Tuple[()]) == "tuple[()]"  # noqa: UP006
    assert nv.type_text(Set[str]) != nv.type_text(set[str])


def test_enum_literals_keep_the_identity_of_the_defining_module():
    import enum

    left = enum.Enum("Flag", ["OPEN"], module="one")
    right = enum.Enum("Flag", ["OPEN"], module="two")
    assert nv.type_text(Literal[left.OPEN]) != nv.type_text(Literal[right.OPEN])


@dataclass(frozen=True)
class _HiddenField:
    name: str = dataclasses.field(init=False, default="")


class _Parent:
    pass


class _Intermediate(_Parent):
    pass


@dataclass(frozen=True)
class _Indirect(_Intermediate):
    pass


@pytest.mark.parametrize("view", [_HiddenField, _Indirect])
def test_an_unrepresented_constructor_or_base_is_refused(monkeypatch, view):
    monkeypatch.setattr(nv, "VIEW_CLASSES", (view,))
    with pytest.raises(TypeError):
        nv.describe_views()
