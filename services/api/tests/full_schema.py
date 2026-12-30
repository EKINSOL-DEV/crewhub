"""CL-923: the schema of the app with all the repository's plugins, for the few test modules that make that app describe itself (a 400 answer asks for it).

It takes about half a second and is built once per RUN (`conftest._run_schema`: the other workers read it), in the set-up of the first test that asks, so no test carries it in its own time. A module asks with
`from full_schema import full_schema` and `pytestmark = pytest.mark.usefixtures("full_schema")`. A test that needs it and does not ask still gets the real schema, but pays for it itself.
"""

import pytest

import conftest

_built: list[object] = []


@pytest.fixture(scope="session")
def full_schema(tmp_path_factory: pytest.TempPathFactory) -> None:
    if not _built:  # each module that imports the fixture has its own copy of it
        key = conftest._warm_route_set(tmp_path_factory.mktemp("full-schema"), None)
        assert key in conftest._schemas
        _built.append(key)
