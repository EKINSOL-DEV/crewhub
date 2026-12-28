"""The rows of `test_permission_parity_roles_on` for the callers that are no agent, in a world of their own."""

from permission_parity_world import World
from test_permission_parity import world as world
from test_permission_parity_roles_on import OTHERS, Case, answers_as_written, rows
from test_permission_parity_roles_on import as_every_row_starts as as_every_row_starts
from test_permission_parity_roles_on import roles_on as roles_on
from test_permission_parity_roles_on import with_the_plugins as with_the_plugins


@rows(*OTHERS)
def test_a_row_answers_as_before_or_as_written(world: World, case: Case) -> None:  # noqa: F811
    answers_as_written(world, case)
