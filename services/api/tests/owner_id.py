"""CL-491, CL-752: the owner's id in the tests, in ONE name. A test that means "the owner" writes `OWNER_ID`, never the id itself.

CL-752: the built-in default of `Settings.owner_user_id` names NO ONE (`ids.OWNER_UNSET`), so the tests have an owner of their own, written here once:
`conftest.py` sets `CHL_OWNER_USER_ID` to it (at import, and again in every test's autouse fixture after the caller's variables are cleared), passes
it to its own apps, and the tests' seed (`tests/fixtures/seed-users/users.yaml`) makes it an enabled admin. A test about the default ITSELF removes
the variable and asserts the built-in value (`test_owner_none_said.py`)."""

OWNER_ID: str = "test-owner"
