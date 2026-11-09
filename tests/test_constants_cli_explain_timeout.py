"""The CLI explain request timeout is the embedder wait plus the HyDE bound plus a named margin (C8, S41)."""

from archon_search.constants import (
    CLI_EXPLAIN_REQUEST_TIMEOUT_MARGIN_SECONDS,
    CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS,
    EMBED_WAIT_SECONDS,
    SEARCH_TIMEOUT_SECONDS,
)


def test_explain_timeout_is_120_plus_30_plus_a_five_second_margin() -> None:
    assert EMBED_WAIT_SECONDS == 120
    assert SEARCH_TIMEOUT_SECONDS == 30.0
    assert CLI_EXPLAIN_REQUEST_TIMEOUT_MARGIN_SECONDS == 5.0
    assert CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS == (
        EMBED_WAIT_SECONDS + SEARCH_TIMEOUT_SECONDS + CLI_EXPLAIN_REQUEST_TIMEOUT_MARGIN_SECONDS
    )
    assert CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS == 155.0
    assert isinstance(CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS, float)
