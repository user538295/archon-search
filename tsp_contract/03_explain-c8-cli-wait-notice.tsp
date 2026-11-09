// C8 — CLI wait notice and explain request timeout (Presentation, internal; constants in constants.py).
// Explain keeps its embedder wait unbounded server-side (the weights load on the first embed with no timeout; the cache's 120 s bounds only a call that waits for another call's lazy make_embedder), so the CLI tells the user and stops waiting late. The notice is cli/_helpers._wait_notice (a daemon thread and a lock-guarded event, named below); the timeout and the notice delay are the constants CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS, CLI_EXPLAIN_REQUEST_TIMEOUT_MARGIN_SECONDS and CLI_WAIT_NOTICE_DELAY_SECONDS in constants.py, and tests/test_constants_cli_explain_timeout.py pins the timeout pair.
namespace CliWaitNoticeContract;

// Shared helper cli/_helpers._wait_notice(message) in cli/_helpers.py (boundary rule 3 forbids importing a sibling command; "the helper may be reused later" by other commands). A context manager around the blocking call: starts a daemon thread that waits on an event for the delay and prints ONE stderr line when the delay passes, and the block's exit on every path (return, error, SystemExit, KeyboardInterrupt) sets the event under a lock and joins the thread, so no late line appears. cli/explain.py wraps its httpx.post in it with its _WAIT_NOTICE text.
model WaitNotice {
  // constants.CLI_WAIT_NOTICE_DELAY_SECONDS (5.0 s), read at call time by _wait_notice so a unit test can patch it and not wait.
  delay_seconds: float64;
  // "Still working. Explain can take 2 minutes or more on a cold start." The text makes no promise of an upper bound.
  text: string;
}

// The request timeout, a named constant in constants.py, CLI_EXPLAIN_REQUEST_TIMEOUT_SECONDS with CLI_EXPLAIN_REQUEST_TIMEOUT_MARGIN_SECONDS (defined next to EMBED_WAIT_SECONDS, around lines 122-136; the search pair CLI_SEARCH_REQUEST_TIMEOUT_SECONDS and its _MARGIN_SECONDS are at lines 24-29): EMBED_WAIT_SECONDS (constants.py:122, 120 s; tests/test_config.py:1442 pins it equal to the cache's waiter bound, so no private copy is needed) + SEARCH_TIMEOUT_SECONDS (30 s, the HyDE cap) + a named margin of 5 s = 155 s, pinned by tests/test_constants_cli_explain_timeout.py, like tests/test_constants_cli_search_timeout.py (the pin test fixes the 5 s margin and the resulting 155 s value, as the sibling test pins real bounds; a test that only asserts the constant exceeds EMBED_WAIT_SECONDS + SEARCH_TIMEOUT_SECONDS would check only that the margin is above zero). The 120 + 30 + 5 sum is the BRIEF's rationale for a patient client and the limit is a client patience limit, NOT a bound the server enforces: the 120 s bounds only a call that waits for another call's lazy make_embedder, the weights load on the first embed with no server timeout, [rag_fusion].timeout_seconds is operator-configurable and no bound was found around the reranker calls in pipeline.explain. Passed as a plain float, like every other CLI command (plan Q16): a connect timeout also waits the full value: against an unreachable host the CLI waits the full ~155 s (search waits 65 s) and the 5 s notice still says "Still working. Explain can take 2 minutes or more on a cold start." although the server was never reached (known limitation; no change in scope).
// The stop message is accurate: the server cancels only the waiting request, the weight-load thread keeps running, so running the command again joins the load already in progress instead of restarting it (plan S60).
// httpx applies the value per phase; with one non-streamed answer a read timeout of 155 s means "no answer". ReadTimeout is caught in cli/explain.py before the generic handler (a ConnectTimeout keeps meaning "server not running"); the message is formatted from the constant:
//   stderr "No answer after 155 s. The server may still be loading models. Run again."  exit 1
// Closing the connection makes the server cancel the abandoned call (CancelOnDisconnectMiddleware lists /explain, ADR 19; plan S60).
model ExplainRequestTimeout {
  read_timeout_seconds: float64;
  message: string;
}
