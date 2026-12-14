"""Who a write is done for, when an owner's approved request is being executed (CL-246).

A transaction that executes an approved owner request carries this attribution: every audit row
written in it gets the request's and the login's id (`domain/audit.py`), so no row of the change
can be told apart from the approval it rests on. Weak keys: it disappears with the transaction.
"""

from dataclasses import dataclass
from weakref import WeakKeyDictionary

from crewhub_loops.domain.tx import Tx


@dataclass(frozen=True)
class Approval:
    request_id: str
    login_id: str


_approvals: WeakKeyDictionary[Tx, Approval] = WeakKeyDictionary()


def bind(tx: Tx, approval: Approval) -> None:
    _approvals[tx] = approval


def current(tx: Tx) -> Approval | None:
    return _approvals.get(tx)
