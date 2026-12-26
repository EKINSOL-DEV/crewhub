"""What only takes access away is done, also when its history line cannot be written.

`aside` is the ONE way: in the same save, only a history line or an event that refreshes a page may
fail apart. What belongs to the change itself (tickets that go back, lines that end) never goes
through here. Nor does a history line that something reads to decide: `stood_then` (an agent taken
out of a project) and `intake_reopened`. Look who reads the line before you add one."""

from collections.abc import Callable

from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso


def aside(
    tx: Tx,
    write: Callable[[], object],
    *,
    who: str,
    what: str,
    needed: bool,
    history: bool = True,
) -> None:
    """`needed`: it does not only take away, so a failure takes everything back. A failure for which
    SQLite itself took everything back (a full disk) is always raised, the first one and not that of
    the savepoint that is gone with it: nothing was done.

    The log says who, what and when, once this is saved. Never the text of the error, nor where it
    came from: the line that failed can hold the fingerprint of a key."""
    first: list[Exception] = []
    try:
        with tx.savepoint():
            try:
                write()
            except Exception as fault:
                first.append(fault)
                raise
    except Exception as fault:
        if needed or not tx.conn.in_transaction:
            raise (first or [fault])[0]  # noqa: B904
        lost = "Not in the history" if history else "Not announced"
        tx.errors.append(f"{lost}: {now_iso()}, {who}, {what} ({type(fault).__name__})")
        tx.not_in_history |= history
