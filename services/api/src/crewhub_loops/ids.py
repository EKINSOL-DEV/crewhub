"""Prefixed ids: prefix + 12 Crockford base32 chars (`tk_7Q2M…`), and ticket refs."""

import re
import secrets
from typing import Literal

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ID_LEN = 12

PREFIXES = {
    "project": "pr_",
    "ticket": "tk_",
    "label": "lb_",
    "comment": "cm_",
    "link": "ln_",
    "attachment": "at_",
    "delivery": "dl_",
    "notification": "nt_",
    "release": "rl_",
    "milestone": "ms_",
    "milestone_handoff": "mh_",
    "repo": "rp_",
    "report": "rt_",  # CL-498 (rp_ is the repo's)
    "report_comment": "rc_",
    "tutorial_run": "tr_",
    # Agents Management (CL-41). A lane is `la_`: the plan's `ln_` is the link's.
    "lane": "la_",
    "profile": "pf_",
    "policy_override": "po_",
    "agent_right": "ar_",
    "agent_action": "aa_",
    "delegation": "dg_",
    "host": "hs_",
    "deploy": "dp_",  # CL-128
    "lead_start": "ls_",  # CL-233 2c: a request to start a lead that is gone
    "host_task": "ht_",  # CL-259 step 5: a plugin's fixed task for a machine
    "cli_login_code": "lc_",  # CL-246: the code the owner types in a terminal
    "cli_login": "cl_",  # CL-246: the login a terminal got for it
    "owner_request": "or_",  # CL-246: what a login asks the owner to approve
    "automation": "au_",  # CL-312 S1: an automation of a project
    "automation_run": "ur_",  # CL-312 S4: one run of an automation for one event
    "scheduled_task": "st_",  # CL-497 S2: a scheduled task of a project
    "scheduled_run": "sr_",  # CL-497 S4: one slot of a scheduled task
    "checklist": "ck_",  # CL-373 b: the list an automation puts on a ticket
    "checklist_item": "ci_",  # CL-373 b: one line of it
    "brief": "br_",  # CL-936: what a plugin gives an agent to do, in memory only
    "project_link": "pl_",  # CL-546: a link on a project's Overview
    "thread": "th_",  # CL-969: a conversation in Threads
}

_BODY = f"[{CROCKFORD}]{{{ID_LEN}}}"
TICKET_ID_RE = re.compile(rf"^tk_{_BODY}$")
ATTACHMENT_ID_RE = re.compile(rf"^at_{_BODY}$")
RELEASE_ID_RE = re.compile(rf"^rl_{_BODY}$")
# `CL-111`, or for a subtask `CL-111.2` (CL-111): the parent's key and a counter of 1-3 digits.
TICKET_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,7}-[1-9][0-9]{0,8}(\.[1-9][0-9]{0,2})?$")
# A herdr pane id, `w<workspace>:p<pane>` (CL-211): herdr's workspace and pane parts are letters
# and digits (`w17:p3A`, `wT:p1`, `wZ:p1W`; the longest seen has 3 characters each, the bound
# allows 6 and 8). The ONE definition of this shape on the server: the contract, the lanes, the
# lane lines and the runtime observations import it. An identifier only: no path or shell
# character, bounded. (scripts/team-probe.sh, clients/lane_sweep.py and clients/crewhub_restore.py
# are stdlib-only files that carry the same text;
# `test_the_pane_id_pattern_copies_equal_the_servers` in
# tests/test_lane_watch_pinned_to_the_contract.py pins all three to this one, crewhub_restore's
# without the anchors.)
PANE_ID_PATTERN = r"^w[0-9A-Za-z]{1,6}:p[0-9A-Za-z]{1,8}$"
PANE_ID_RE = re.compile(PANE_ID_PATTERN)

# The model id of an OBSERVED lane (CL-212): what `--model` says on the lane's command line. A
# family, a dash, an id of letters, digits, dots and dashes, and optionally the ONE known bracket
# form `[1m]` (the 1M-context variant, `claude-opus-5-5[1m]`). It ends up in argv and in the page,
# so it stays a strict identifier. The ONE definition on the server (`domain/runtime.py` imports
# it); scripts/team-probe.sh is stdlib-only and carries the same text (`MODEL`):
# `test_the_observed_model_pattern_copy_equals_the_servers` in
# tests/test_lane_watch_pinned_to_the_contract.py pins that copy to this one. NOT the
# model a plan or a profile TYPES into a pane (`agent_validation.MODEL_RE`, agentctl's `MODEL`):
# those are their own, looser shapes and are not touched.
OBSERVED_MODEL_PATTERN = r"^(claude|gpt|o[0-9]|gemini)-[a-z0-9.-]{1,48}(\[1m\])?$"
OBSERVED_MODEL_RE = re.compile(OBSERVED_MODEL_PATTERN)
MILESTONE_ID_RE = re.compile(rf"^ms_{_BODY}$")
HANDOFF_ID_RE = re.compile(rf"^mh_{_BODY}$")
REPO_ID_RE = re.compile(rf"^rp_{_BODY}$")
LANE_ID_RE = re.compile(rf"^la_{_BODY}$")
PROFILE_ID_RE = re.compile(rf"^pf_{_BODY}$")
POLICY_OVERRIDE_ID_RE = re.compile(rf"^po_{_BODY}$")
AGENT_RIGHT_ID_RE = re.compile(rf"^ar_{_BODY}$")
AGENT_ACTION_ID_RE = re.compile(rf"^aa_{_BODY}$")
DELEGATION_ID_RE = re.compile(rf"^dg_{_BODY}$")
HOST_ID_RE = re.compile(rf"^hs_{_BODY}$")
DEPLOY_ID_RE = re.compile(rf"^dp_{_BODY}$")
# `CL-M3`: the project key, `M`, the number. Never a ticket key (a ticket suffix is digits only).
MILESTONE_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{1,7}-M[1-9][0-9]{0,5}$")
PRINCIPAL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")

# CL-752: the BUILT-IN owner id names NO ONE. It is a principal in no database, and every road that
# makes a principal refuses it: the setup (`auth/store.py`), the users road (`auth/service.py`), an
# agent principal (`domain/agent_admin.py`), the lead's name (`seed/config_loader.py`,
# `domain/setup_lead.py`) and the seed (`_RESERVED`). THE THREAT MODEL is an honest mistake (an
# install that never named its owner; a hand-made or adopted database), not hostile code. THE
# INVARIANT (the coordinator's words): (i) for every input that does NOT carry this value, no word
# and no status changes; (ii) an input or a caller that DOES carry it is always REFUSED, with one of
# the words of that road, never accepted and never the owner. The owner in force is the one a person
# chose at setup or named on the host, or the one the install's configuration names
# (`CHL_OWNER_USER_ID`), or nobody, said loudly. A database that already holds a user with this id
# gets the reason `reserved` (`owner_problem`): no owner.
OWNER_UNSET = "owner-unset"
# The ids that can NEVER be an owner: the system principals and the built-in owner id. The ONE
# set every owner check reads (`owner_problem`, `auth/owner.py`, piece B's naming); a user id
# elsewhere (`export`, `cutover`) stays a valid owner.
NOT_OWNERS = frozenset({"system", "legacy-import", OWNER_UNSET})
# 64 on every path, also in the host tools' and the MCP tools' copies
# (tests/test_host_name_copies_pinned.py pins them to this one).
PROJECT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")  # immutable


def new_id(prefix: str) -> str:
    """Return `prefix` + 12 random Crockford base32 characters."""
    return prefix + "".join(secrets.choice(CROCKFORD) for _ in range(ID_LEN))


def new_ticket_id() -> str:
    return new_id(PREFIXES["ticket"])


def has_prefix(value: str, prefix: str) -> bool:
    return re.fullmatch(rf"{re.escape(prefix)}{_BODY}", value) is not None


def parse_ticket_ref(ref: str) -> tuple[Literal["id", "key"], str] | None:
    """Classify a `{ref}` path segment: `tk_…` global id or `KEY-n` display key.

    The key is matched case-insensitively and returned upper-cased. `None` = neither.
    """
    if TICKET_ID_RE.match(ref):
        return ("id", ref)
    key = ref.upper()
    if TICKET_KEY_RE.match(key):
        return ("key", key)
    return None
