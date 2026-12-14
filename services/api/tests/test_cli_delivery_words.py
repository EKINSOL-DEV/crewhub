"""CL-610.3: `crewhub deliver next --reason` refused `report_comment` and `scheduled`, and `crewhub deliveries list --state` refused `obsolete`
(argparse, exit 2), although the server accepts them: the CLI's two choice lists were hand copies that fell behind. They are the server's words, in its order.

The two lines are read from the text (executing the whole script costs 150 ms)."""

import ast
import re
from pathlib import Path
from typing import get_args

from crewhub_loops.contracts.common import DeliveryReason, DeliveryState

SCRIPT = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"


def test_the_cli_offers_every_delivery_reason_and_state_of_the_server() -> None:
    text = SCRIPT.read_text()
    for name, words in (("DELIVERY_REASONS", DeliveryReason), ("DELIVERY_STATES", DeliveryState)):
        found = re.search(rf"^{name} = (\(.*\))$", text, re.M)
        assert found is not None, name
        assert ast.literal_eval(found.group(1)) == get_args(words), name
        assert text.count(f"choices={name}") == 1, name
