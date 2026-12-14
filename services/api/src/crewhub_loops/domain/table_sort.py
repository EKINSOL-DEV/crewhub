"""Column sort for the tables that page from the server (CL-277: List, Archive, Releases).

A route takes `sort` (a closed `Literal` of its own columns) and `dir`. The column name never
reaches SQL: each domain function owns a dict `column -> fixed SQL expression` and looks the name
up. No sort at all means the caller does not use this module, so its query and its 2-value cursor
stay exactly as they were.

The cursor of a sorted page is `[value, id, "column:dir"]`: the sort expression and the id of the
last row (the id breaks ties, in the same direction), and the sort it was made under. A cursor made
under another sort, or an old 2-value one, is refused (400 `validation_error`): the client starts
again at page one.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import decode_cursor, encode_cursor

SortDir = Literal["asc", "desc"]

# A missing value sorts last when ascending (first when descending), like the web's own sort.
LAST_TEXT = "char(1114111)"
LAST_NUMBER = "9223372036854775807"


@dataclass(frozen=True)
class Sort:
    column: str
    dir: SortDir = "asc"

    @property
    def tag(self) -> str:
        return f"{self.column}:{self.dir}"


def make_sort(column: str | None, direction: SortDir) -> Sort | None:
    return None if column is None else Sort(column, direction)


def expression(sort: Sort, expressions: Mapping[str, str]) -> str:
    """The fixed SQL of the column. A name outside the dict is a bug in the caller, never SQL."""
    try:
        return expressions[sort.column]
    except KeyError:
        raise ApiError("validation_error", "Unknown sort column", {"field": "sort"}) from None


def keyset_clause(
    sort: Sort, expr: str, id_column: str, cursor: str | None, params: list[object]
) -> str | None:
    """`WHERE` part that continues after the cursor's row, or None on page one."""
    after = decode_cursor(cursor, 3)
    if after is None:
        return None
    if (
        after[2] != sort.tag
        or isinstance(after[1], (list, dict))
        or isinstance(after[0], (list, dict))
    ):
        raise ApiError(
            "validation_error",
            "Invalid cursor: it was made under another sort",
            {"field": "cursor"},
        )
    params += [after[0], after[1]]
    return f"({expr}, {id_column}) {'>' if sort.dir == 'asc' else '<'} (?, ?)"


def order_by(sort: Sort, expr: str, id_column: str) -> str:
    word = "ASC" if sort.dir == "asc" else "DESC"
    return f" ORDER BY {expr} {word}, {id_column} {word}"


def next_cursor(sort: Sort, last_value: object, last_id: object) -> str:
    return encode_cursor([last_value, last_id, sort.tag])
