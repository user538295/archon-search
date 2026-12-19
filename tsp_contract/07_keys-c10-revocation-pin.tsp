// C10 — Revocation freshness (Interface Adapters <-> Frameworks & Drivers). An UNCHANGED seam, pinned by new tests only.
// Rule (brief Core Flow 4): a revoked key's token gets 401 on the very next request on REST and on /mcp, with no restart, from any interface that revoked it; a call already running when the key is revoked finishes (nothing cancels it; stated behaviour, not tested: out of scope).
// How it already holds, no code change: APIKeyMiddleware.dispatch calls middleware_auth.authenticate_token on every request, /mcp included (mounted on the same app, bind_sessions=True). Step 1 reads KeyStore.active_keys(), which re-parses keys.json when its file signature (mtime_ns, size, inode) changed; every write is an atomic temp-file rename, so the signature changes with each revoke. Step 3 (the legacy default key) rejects a token whose hash is a revoked or expired record. An MCP session opened before the revoke carries the same bearer token on its next request, so it is rejected by the middleware before the MCP library sees it; the session-to-credential binding (_session_principal, hash of the token) is unchanged.
// The matrix the tests pin: revoke through REST, through the MCP tool and through the CLI; then call REST and /mcp with the old token; then a request on an MCP session opened before the revoke; plus one CLI smoke on a real server (revoke, then a REST call returns 401).
namespace RevocationPinContract;

enum Revoker {
  rest,
  mcp_tool,
  cli,
}

enum Probe {
  rest_request,
  mcp_new_session,
  mcp_session_opened_before_revoke,
}

model RevocationExpectation {
  revoked_by: Revoker;
  probe: Probe;
  // Every cell of the matrix.
  status: 401;
}

// The one exception to "a key can revoke itself": the current default key (C3) is refused and keeps working.
