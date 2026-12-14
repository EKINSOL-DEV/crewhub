"""CL-610.12: the key-like text rule reads the ONE table of the product's token prefixes."""

from crewhub_loops.auth.token_shapes import TOKEN_PREFIXES
from crewhub_loops.textsafe import has_key


def test_every_token_prefix_of_the_table_is_key_like_and_a_short_or_plain_text_is_not() -> None:
    for prefix in TOKEN_PREFIXES.values():  # agent key, terminal login, host key, setup code
        assert has_key(f"note {prefix}abcdefgh tail")  # the prefix and 8 body characters
        assert has_key(prefix + "A" * 43)  # a whole token
        assert not has_key(prefix + "abcdefg")  # 7 are not enough
    assert "chs_" in TOKEN_PREFIXES.values()
    assert not has_key("the setup code is typed in the terminal")  # a plain sentence
