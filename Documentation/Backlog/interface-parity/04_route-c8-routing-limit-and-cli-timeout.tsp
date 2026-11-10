// C8 — The routing time limit and the CLI request timeout (constants.py). Use Cases <-> Presentation, through named constants only.
// ROUTING_TIMEOUT_SECONDS = 30.0 replaces the literal `timeout=30.0` of routes_route.py:140. It is its own constant, not SEARCH_TIMEOUT_SECONDS (the search budget): the two have different meanings and raising one must not raise the other. RouteService reads it from the service module's own alias at call time (the S2/S3 seam: tests patch the service module, no adapter alias).
// CLI_ROUTE_REQUEST_TIMEOUT_MARGIN_SECONDS = 5.0 and CLI_ROUTE_REQUEST_TIMEOUT_SECONDS = ROUTING_TIMEOUT_SECONDS + margin = 35.0: "a little above 30 s", so the server's 504 arrives first and the CLI's own read timeout fires only when the server does not answer at all. Assumption: only the embedding wait is bounded by the 30 s limit; the collection listing and the router construction run outside it, unbounded, exactly as in today's handler (routes_route.py:120-129), so the 504 beats the CLI's 35 s read timeout only when they take under 5 s. Same margin value as CLI_SEARCH_REQUEST_TIMEOUT_MARGIN_SECONDS. Both are plain Final[float] values with a comment, pinned by a test like tests/test_constants_cli_explain_timeout.py (the sum, the margin, and that the CLI timeout exceeds the limit).
// The TODO above SEARCH_TIMEOUT_SECONDS ("make configurable via config.py (see /route for parity)", constants.py:19) points at a literal that no longer exists after this slice: its pointer is rewritten to name ROUTING_TIMEOUT_SECONDS. Making either limit configurable stays a Future Iteration (the brief's "configurable routing time limit").
// Read-timeout message of the CLI (httpx.ReadTimeout): own constant in cli/route.py, formatted from CLI_ROUTE_REQUEST_TIMEOUT_SECONDS, telling the user the server may still be loading models and to run the command again; stderr, exit 1. A 504 body from the server is a different path (the server's own "routing timed out" through _error_message), and it ends with the same run-again hint, from the same constant: on a cold embedder (a call before the server's model warm-up has finished, or after it failed) the server's 504 arrives first, so the hint cannot hang on the read timeout alone.
namespace RouteLimitContract;

model RouteLimits {
  routing_timeout_seconds: float64;
  cli_request_timeout_margin_seconds: float64;
  cli_request_timeout_seconds: float64;
}

// Values at the time of writing: 30.0, 5.0, 35.0.
