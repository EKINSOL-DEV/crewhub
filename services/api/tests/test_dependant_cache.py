"""CL-328: the tests' cache of FastAPI's dependency trees (conftest.py) must not change what a route runs. FastAPI inserts a route's router- and
route-level dependencies (require_admin, the write boundary, ...) into the tree it gets back; a cache that handed out the same object would pile them
up in every later app (a route running its guards 2, 3, ... times). In memory: for every route of the real app, the cached tree, after FastAPI's own
insert, equals an uncached one, however often it is asked for."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, _IncludedRouter

import conftest
from crewhub_loops.api.main import create_app
from crewhub_loops.settings import Settings


def flat(dep: Dependant) -> list:
    return [dep.call, *[c for sub in dep.dependencies for c in flat(sub)]]


def api_routes(router) -> Iterator[APIRoute]:
    for route in router.routes:
        if isinstance(route, _IncludedRouter):
            yield from api_routes(route.original_router)
        elif isinstance(route, APIRoute):
            yield route


PARTS = 4  # CL-722: the 382 routes are checked in four tests (every route in exactly one: `routes[part::PARTS]`), each under 50 ms; the 0.10 s was one loop over every route


@pytest.mark.parametrize("part", range(PARTS))
def test_a_cached_tree_is_a_fresh_copy_equal_to_an_uncached_one_every_time(
    part: int, tmp_path: Path
) -> None:
    tmp = tmp_path
    settings = Settings(
        state_dir=tmp,
        db_path=Path(":memory:"),
        uploads_dir=tmp / "u",
        config_dir=Path(__file__).resolve().parents[3] / "config",
        watchdog_mode="off",
    )
    routes = list(api_routes(create_app(settings).router))
    assert len(routes) > 200
    for route in routes[part::PARTS]:
        ask = dict(path=route.path, call=route.endpoint, scope="function")
        plain = conftest._real_get_dependant(**ask)
        for _ in range(
            3
        ):  # what routing.py does with what it gets: insert at the front, for every router- and route-level dependency
            got = conftest._cached_get_dependant(**ask)
            assert flat(got) == flat(plain), route.path
            got.dependencies.insert(0, got.dependencies[0] if got.dependencies else got)
            got.query_params.append(None)
        assert flat(conftest._cached_get_dependant(**ask)) == flat(plain), route.path


def test_the_cached_yaml_hands_out_its_own_copy_and_a_bad_text_still_raises() -> None:
    """CL-396: the same text is parsed once, but what a caller edits is never seen by the next one; the cached response field is the field a fresh call makes."""
    import yaml

    first = yaml.safe_load("a: [1, 2]\n")
    first["a"].append(3)
    assert yaml.safe_load("a: [1, 2]\n") == {"a": [1, 2]}
    for _ in range(2):  # nothing is cached for a text that does not parse
        try:
            yaml.safe_load("a: [1\n")
        except yaml.YAMLError:
            continue
        raise AssertionError("a broken text parsed")
    from pydantic import BaseModel

    class Out(BaseModel):
        n: int

    import fastapi.routing as routing

    assert routing.create_model_field(
        "Response_x", Out, mode="serialization"
    ) is routing.create_model_field("Response_x", Out, mode="serialization")
    assert routing.create_model_field("Response_x", Out, mode="serialization").name == "Response_x"
