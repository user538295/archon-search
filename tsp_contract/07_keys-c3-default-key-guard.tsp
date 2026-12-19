// C3 — Current default key identity and the revoke refusal (Entities <-> Use Cases).
// Rule (brief Key Decisions, option C): revoking the record that matches the server's current default key is refused with one fixed text on every interface, because revoking it would lock out REST, /mcp and the CLI together (middleware_auth.authenticate_token step 3 rejects a legacy api_key whose hash is a revoked or expired record) and the way back is local file edits plus a restart.
// The guard is NEW behaviour: today KeyStore.revoke of that record succeeds and the lock-out follows.
//
// "Is the default key's record" = the record has an id (not a TOML synthetic), is still active, and its token_hash equals hash_token(<current default token>), compared in constant time. The current default token is read through the service's read-only peek_current_token callable (C4), an async () -> str | None: app.state.api_key on REST and on a mounted MCP, where it returns the same value the rotation reader does; load_key() wrapped in a coroutine on a stand-alone MCP app, which never generates or writes .search.env (the rotation reader there uses load_or_generate_key and may create it). None means nothing is guarded: the guard is skipped and the revoke goes on (the stand-alone fallback maps a None from load_key() and the ConfigError of a bad ARCHON_SEARCH_API_KEY to None).
//   - The original default key (in .search.env) has no record until it is rotated, and a token from ARCHON_SEARCH_API_KEY has one only when some record's hash equals it (a token an earlier rotation recorded, or any token `key create` issued, possibly non-admin or in another namespace): with no record there is nothing to protect and a revoke by id never reaches it; with one, the guard applies.
//   - After a rotation the new record carries hash_token(new token): that record is the default key and is refused.
//   - After a rotation with a grace period the OLD default key's record is active but no longer current: it stays revocable.
//   - A record that is already revoked is not guarded: revoke stays idempotent, no write, success.
// Atomicity: the check and KeyStore.revoke run inside key_store.rotation_lock (lock order rotation_lock, then the store's own lock, the order rotate_and_persist_default_key already uses), so a concurrent rotation cannot change which record is current between the check and the write.
// The refusal is the kind key_conflict (409, MCP code conflict; C2), one of two fixed texts (constants in services/keys_service.py) chosen by whether ARCHON_SEARCH_API_KEY is set (os.environ read at call time, as the rotate conflict check does):
//   unset: DEFAULT_KEY_REVOKE_REFUSED_DETAIL      "the current default key cannot be revoked; run 'key rotate' to replace it"
//   set  : DEFAULT_KEY_REVOKE_REFUSED_ENV_DETAIL  "the current default key cannot be revoked; it comes from ARCHON_SEARCH_API_KEY: unset that variable and restart the server, then run 'key rotate' to replace it"
// With the variable set, key rotate answers the 409 env conflict on every interface, so the first text alone would be a dead end; the guard can still fire then, because the variable may hold a token some record holds (the "no record" rule above holds only for a token no record's hash equals). The second text says "run key rotate" and not "repeat this command" because a server started with the variable set writes that token to .search.env (load_or_generate_key calls persist_key at startup, key_manager.py), so after the unset and the restart it reads the same key from the file: the record is still the current default key, a repeated revoke would be refused again, and key rotate, no longer blocked, is the way to retire it.
namespace DefaultKeyGuardContract;

model KeyRecordRef {
  id: string | null;
  token_hash: string;
  status: "active" | "revoked";
}

interface DefaultKeyGuard {
  // True when the record is the current default key's record (rule above); false when currentToken is null (nothing is guarded). The current token comes from peek_current_token of C4.
  isCurrentDefault(record: KeyRecordRef, currentToken: string | null): boolean;
}

enum RevokeDecision {
  // Not found: unknown id, literal "null", or a key the caller may not touch.
  notFound,
  // The record is the current default key: refused.
  refused,
  // Already revoked: success, no write.
  alreadyRevoked,
  // Moved to revoked.
  revoked,
}
