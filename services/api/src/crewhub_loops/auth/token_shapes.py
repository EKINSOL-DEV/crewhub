"""CL-610.8: the prefixes of the product's own tokens, in ONE place. A token is its prefix plus
`TOKEN_BODY`.

Two readers. The four auth modules take their prefix and their pattern from here. The secret guard
of `scripts/check.sh` looks for every one of them in the tree; it gets them through
`scripts/secret_pattern.py`, which reads this file as text, without the package. A new kind of
token is added HERE, so the guard knows it from that moment. Keep this file a plain table: two
literal assignments and nothing imported.
"""

TOKEN_PREFIXES = {
    "agent_key": "chl_",  # auth/agents.py
    "terminal_login": "chp_",  # auth/cli_logins.py
    "host_key": "chh_",  # auth/hosts.py
    "setup_code": "chs_",  # auth/setup_token.py
}
# the shape of secrets.token_urlsafe(32): a pattern, not a secret
TOKEN_BODY = "[A-Za-z0-9_-]{43}"  # noqa: S105
