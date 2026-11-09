// C8 — CLI wait notice and explain request timeout (Presentation, internal; constants in constants.py).
// Explain keeps its embedder wait unbounded server-side (the weights load on the first embed with no timeout; the cache's 120 s bounds only a call that waits for another call's lazy make_embedder), so the CLI tells the user and stops waiting late. Nothing like it exists in cli/ today (no thread or timer use).
namespace CliWaitNoticeContract;

// Shared helper in cli/_helpers.py (boundary rule 3 forbids importing a sibling command; "the helper may be reused later" by other commands). A context manager around the blocking call: starts a timer, prints ONE stderr line when the delay passes, and is cancelled on every exit path (return, error, SystemExit) so no late line appears.
model WaitNotice {
  // Named constant, about 5 s; monkeypatchable so unit tests do not wait.
  delay_seconds: float64;
  // "Still working. Explain can take 2 minutes or more on a cold start." The text makes no promise of an upper bound.
  text: string;
}

// The request timeout, a named constant in constants.py beside CLI_SEARCH_REQUEST_TIMEOUT_SECONDS and its _MARGIN_SECONDS: EMBED_WAIT_SECONDS (constants.py:122, 120 s; tests/test_config.py:1442 pins it equal to the cache's waiter bound, so no private copy is needed) + SEARCH_TIMEOUT_SECONDS (30 s, the HyDE cap) + a named margin of 5 s = 155 s, pinned by a test like tests/test_constants_cli_search_timeout.py (the pin test fixes the 5 s margin and the resulting 155 s value, as the sibling test pins real bounds; a test that only asserts the constant exceeds EMBED_WAIT_SECONDS + SEARCH_TIMEOUT_SECONDS would check only that the margin is above zero). The 120 + 30 + 5 sum is the BRIEF's rationale for a patient client and the limit is a client patience limit, NOT a bound the server enforces: the 120 s bounds only a call that waits for another call's lazy make_embedder, the weights load on the first embed with no server timeout, [rag_fusion].timeout_seconds is operator-configurable and no bound was found around the reranker calls in pipeline.explain. Passed as a plain float, like every other CLI command (plan Q16): a connect timeout also waits the full value: against an unreachable host the CLI waits the full ~155 s (search waits 65 s) and the 5 s notice still says "Still working. Explain can take 2 minutes or more on a cold start." although the server was never reached (known limitation; no change in scope).
// The stop message is accurate: the server cancels only the waiting request, the weight-load thread keeps running, so running the command again joins the load already in progress instead of restarting it (plan S60).
// httpx applies the value per phase; with one non-streamed answer a read timeout of 155 s means "no answer". ReadTimeout is caught in cli/explain.py before the generic handler (a ConnectTimeout keeps meaning "server not running"); the message is formatted from the constant:
//   stderr "No answer after 155 s. The server may still be loading models. Run again."  exit 1
// Closing the connection makes the server cancel the abandoned call (CancelOnDisconnectMiddleware lists /explain, ADR 19; plan S60).
model ExplainRequestTimeout {
  read_timeout_seconds: float64;
  message: string;
}
