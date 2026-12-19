// C7 — CLI `key create`, `key list`, `key revoke` and `key rotate` (Presentation <-> REST over HTTP).
// The CLI is an HTTP client of REST (C5): cli/key_cmd.py imports no other cli/ module except cli/_helpers and nothing from services/ or server/ (ADR 20 rules 3 and 4). It moves onto the shared helpers (_send_or_exit, _error_message, _json_payload, _given, _clean) and the --json convention of cli/jobs_cmd.py instead of its own httpx.Client blocks; errors print through _error_message (so a bare 401 and a 404/409 read as `Error: <detail>`), exit 1.
// Stream rule that stays (the legacy D7 S22 rule of key_cmd.py): the raw token goes to stdout alone, everything else about a created or rotated key goes to stderr, so `$(archon-search key create ...)` yields the token. Under --json, create and rotate print the REST body verbatim (the token inside it) on stdout and nothing else there; the banner and the warnings stay on stderr.
namespace CliKeyContract;

model KeyCreateOptions {
  `namespace`: string;
  label?: string | null;
  // 30d, 12h, 3600s or a timezone-aware ISO 8601 value (parsed locally, as today).
  expires?: string | null;
  // NEW. Sends admin: true. The server refuses it for a non-admin caller (403, the fixed text).
  admin: boolean;
  // NEW. See stream rule.
  json: boolean;
  api_url: string;
  api_key?: string | null;
}

model KeyListOptions {
  `namespace`?: string | null;
  // active (default), revoked or all.
  status: "active" | "revoked" | "all";
  // NEW. The REST body re-serialised with indent 2 and sorted keys; nothing else on stdout.
  json: boolean;
  api_url: string;
  api_key?: string | null;
}

model KeyRevokeOptions {
  // Positional.
  key_id: string;
  // Skip the confirmation prompt (required when stdin is not a terminal).
  yes: boolean;
  // NEW. With --json the prompt goes to stderr (click.confirm(..., err=True)) and so does "Aborted." after an interactive no, so stdout holds only the REST body; without --json both stay on stdout as today.
  json: boolean;
  api_url: string;
  api_key?: string | null;
}

model KeyRotateOptions {
  // 7d, 12h, 3600s; absent means the server's [auth].rotate_grace_seconds.
  grace?: string | null;
  // NEW.
  json: boolean;
  api_url: string;
  api_key?: string | null;
}

enum ExitCode {
  ok: 0,
  failure: 1,
  usage: 2,
}

// key create: 201 prints the token to stdout, then to stderr the banner "Store this token safely" and the metadata, which now include `admin` (true or false).
//   NEW note, stderr, printed whenever --admin is given (plan Q21; an admin key is server-wide because the middleware takes admin from the record, whichever namespace the key is created in): "NOTE: an admin key manages keys in every namespace and runs the server-wide admin operations, whatever its --namespace; its searches and ingests stay in its own namespace."
//   NEW warning, stderr, printed only when --admin is given and --expires is not, after the note: "WARNING: this admin key never expires; revoke it with `archon-search key revoke <id>` when the job is done." Both texts are CLI constants (plan Q2): REST and MCP callers get no note and no new response field. They are printed after the token so stdout is unchanged.
// key list: one row per key, the existing columns plus the admin flag; "No keys found." and the hidden-revoked-count hint as today (stdout); TOML keys show id null. Free-form server text (label, namespace) is run through _clean.
// key revoke: the key id is put in the URL as ONE path segment by a _key_segment helper of key_cmd.py (quote(key_id, safe="") with "." replaced by "%2E"; an empty id exits 1 with a message), because httpx drops dot segments and a raw id such as ../collections/x would send DELETE /collections/x (plan Q22; the rule of collection._collection_segment, copied because ADR 20 bars key_cmd.py from importing collection.py). Confirmation prompt as today (non-interactive without --yes is an error, exit 1); success prints "Key <id> revoked." (stdout) or the REST body with --json; the best-effort label lookup stays but no longer uses its own client. 404 prints the server's "not found" text; 409 (the current default key) prints the server's refusal text, which names `key rotate`; the CLI has no special case. DELETE always answers 200, so the dead 204 branch goes.
// key rotate: token on stdout; "Key rotated:" metadata and the old-key lines on stderr; 403 (non-admin), 409 (ARCHON_SEARCH_API_KEY set), 500 print the server text, exit 1.

model OutputRules {
  rules: string[];
}
