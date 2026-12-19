// C4 — Service construction and the shared default-key state (Interface Adapters <-> Use Cases wiring).
// services/container.py gains build_keys_service(store, default_grace_seconds, read_current_token, peek_current_token, publish_new_token) and build_keys_service_from_state(state), next to the jobs, search, explain and route builders. Neither takes a key file: the service resolves key_file with resolve_rotation_key_file() inside its rotate try, so a KeyFileWriteError maps to ROTATE_WRITE_FAILED_DETAIL (C1, C2).
// What the service holds: the one KeyStore (app.state.key_store, the object the auth middleware and both adapters share), the default rotation grace from [auth].rotate_grace_seconds, and three callables: read_current_token and publish_new_token, exactly the shape rotate_and_persist_default_key takes today, and peek_current_token, a read-only reader that only the revoke guard (C3) uses (the rotation reader of a stand-alone MCP app may create .search.env; a guard that only reads must not). Callables rather than the app.state object keep the service free of framework state and let a test pass plain functions.
//   REST: per request, from request.app.state (key_store, config, api_key read live and published back to app.state.api_key).
//   MCP : one service built lazily from create_app's key_store, config and api_key_state (REST's app.state when /mcp is mounted, so both adapters read and publish the same current default key). default_grace_seconds is config.auth.rotate_grace_seconds, and 0 when create_app got no config (the fallback rotate_key has today). When api_key_state is None (only a direct mcp.create_app call: embedded use and tests, since create_mcp_http_app always seeds one) the MCP adapter, not the service, supplies the fallback callables: the rotation reader keeps re-reading .search.env through load_or_generate_key as today, and peek_current_token wraps load_key() in a coroutine (it never generates or writes, so a revoke can never create .search.env; its None, and the ConfigError of a bad ARCHON_SEARCH_API_KEY, are mapped to None, which means nothing is guarded).
//   The key tools register only when key_store is not None, as today (27 tools, 23 without a key store: the count does not change).
// Missing store: the REST routes need none beyond today; MCP keys tools are absent without one.
namespace KeysServiceConstructionContract;

model KeyStoreRef {
  // The one KeyStore of the process.
  id: string;
}

// The current default token, read at call time (app.state.api_key, or the .search.env fallback): async () -> str, the shape rotate_and_persist_default_key takes (Callable[[], Awaitable[str]]).
model CurrentTokenReader {
  read: string;
}

// Called inside the rotation lock only after both writes succeeded; makes the new token current for REST and MCP.
model NewTokenPublisher {
  publish: string;
}

// The read-only current token for the revoke guard: async () -> str | None (Callable[[], Awaitable[str | None]]); never creates or writes a key file. None means nothing is guarded: the guard is skipped and the revoke goes on. The stand-alone MCP fallback wraps the sync load_key() and maps its None and the ConfigError of a bad ARCHON_SEARCH_API_KEY to None.
model CurrentTokenPeek {
  peek: string | null;
}

// request.app.state as the REST builder reads it: key_store, config (for [auth].rotate_grace_seconds) and api_key (read live, published back).
model AppStateRef {
  key_store: KeyStoreRef;
  default_grace_seconds: int32;
  api_key: string;
}

model KeysServiceRef {
  store: KeyStoreRef;
  default_grace_seconds: int32;
  read_current_token: CurrentTokenReader;
  peek_current_token: CurrentTokenPeek;
  publish_new_token: NewTokenPublisher;
}

interface KeysServiceBuilders {
  // REST: per request; reads and publishes through request.app.state.api_key.
  build_keys_service_from_state(state: AppStateRef): KeysServiceRef;
  // MCP: lazily, once; the adapter passes the current-token reader, the read-only peek and the publisher (api_key_state, or the .search.env fallback).
  build_keys_service(
    store: KeyStoreRef,
    defaultGraceSeconds: int32,
    readCurrentToken: CurrentTokenReader,
    peekCurrentToken: CurrentTokenPeek,
    publishNewToken: NewTokenPublisher,
  ): KeysServiceRef;
}
