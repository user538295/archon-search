# Keys — manual checklist (S49, task T-7)

What no automated lane holds: a real MCP agent client against a server managed by launchd (macOS) or systemd (Linux), and the terminal wording of the `key create --admin` note and warning. The revoke-then-`401` wire itself is automated in `tests/integration/test_keys_revocation_e2e.py` (T-1, T-2, T-4) and `tests/smoke/test_keys.py` (T-3, T-6).

## Procedure

1. Register the server with the service manager under a throwaway label and data directory. launchd: a plist whose `ProgramArguments` are `/opt/homebrew/bin/uv run --project <repo> archon-search serve`, `WorkingDirectory` set to the repo, and `EnvironmentVariables` with `PATH` (it must contain `uv`), `HOME`, `ARCHON_SEARCH_PORT`, `ARCHON_SEARCH_DATA_DIR` (symlink its `models` to `~/.archon-search/models`), `ARCHON_SEARCH_CONFIG` and `ARCHON_SEARCH_API_KEY` (a lowercase hex default key: `python -c "import secrets; print(secrets.token_hex(32))"`); then `launchctl bootstrap gui/$(id -u) <plist>`. systemd: the equivalent user unit.
2. Wait until `GET /ready` answers `{"ready": true, ...}`.
3. As the operator, with the default key in `ARCHON_SEARCH_API_KEY`, run `archon-search key create --admin --namespace agent-ops --label <label> --api-url <url>` with stdout and stderr captured separately. Expect: stdout is the 64-character token and a newline only; stderr holds the store-token warning, the key metadata with `admin: true`, then the server-wide note and the no-expiry warning.
4. Run `archon-search key list --api-url <url>`. Expect the new key with `admin: true  status: active`.
5. Connect a real MCP agent client (a library client, then a real agent: Claude Code with `claude -p --mcp-config <file> --strict-mcp-config`, an HTTP server entry with `Authorization: Bearer <token>`) to `<url>/mcp`, call `list_keys` and keep the session going.
6. As the operator, run `archon-search key revoke <id> --yes --api-url <url>` while the agent session is open. Expect `Key <id> revoked.`.
7. In the open session call `list_keys` again. Expect a rejection and, in the server log, `POST /mcp 401 Unauthorized`. A new session with the same token is rejected the same way.
8. With the default key, call `list_keys` over MCP and run `archon-search key list --status all`. Expect both to work and the agent key to show `status: revoked`.
9. Read the server log. Expect `POST /keys 201`, `DELETE /keys/<id> 200`, `POST /mcp 401` for the agent's later requests, and no token in any log line.
10. Clean up: `launchctl bootout gui/$(id -u)/<label>`, remove the throwaway data directory.

## Run 2026-12-21 (macOS, launchd)

Executed by the implementing agent against this repository at the S7 head, as a real launchd job (`com.archon.search.s7manual`, port 18741, throwaway data directory under `/tmp`). The pre-existing `com.archon.search` registration on this machine was left alone: its `run-server.sh` is missing and the job exits with `taskpolicy: posix_spawn: No such file or directory`, which predates this slice.

Scope limit: the service was registered by a hand-written launchd plist running the same entry point (`archon-search serve`), not by the product's own `archon-search wizard` and `archon-search install`. Those would rewrite the operator's own registration under `~/.archon-search` (the label `com.archon.search` is fixed) and install packages, so they were not run here. Repeat steps 1 to 10 after `archon-search wizard` and `archon-search install` on a machine where that is acceptable, and record the HTTP status the client saw in step 7 (the server log shows `401`).

### Run A: library client (fastmcp over streamable HTTP)

| Step | Result |
| --- | --- |
| 2 | launchd started the job; `/ready` answered `{"ready":true,"checks":{"storage":"ok","models":"ok","sync":"ok"}}` |
| 3 | exit 0; stdout 65 bytes (64 hex characters and a newline), a full-match check on `[0-9a-f]{64}\n` passed; stderr as quoted below |
| 4 | `id: 4498c158-...  namespace: agent-ops  admin: true  status: active  ...  label: s49-agent` |
| 5 | the client saw 27 tools including the four key tools; `list_keys` answered the one key with `admin` true |
| 6 | `Key 4498c158-8069-461b-9498-e615feb890eb revoked.`, exit 0 |
| 7 | the open session's next call and a new session were both rejected (`MCPError: Server returned an error response`) |
| 8 | the default key's MCP `list_keys` and CLI `key list --status all` worked; the agent key showed `revoked` |
| 9 | log: `POST /keys 201`, `DELETE /keys/4498c158-... 200`, three `POST /mcp 401 Unauthorized`; no token in the log |

### Run B: a real agent (Claude Code 2.1.345, model haiku)

The agent was told to call `list_keys`, run `sleep 30`, then call `list_keys` again, and to report each call. The operator revoked the key through the CLI during the sleep.

| Step | Result |
| --- | --- |
| 3 | `key create --admin --namespace agent-ops --label s49-claude-code` printed the token alone on stdout; key id `2405b37a-ae47-4ef6-b8ca-46dd9ca6633e` |
| 5 | CALL1: `OK, 2 keys (1 revoked "s49-agent", 1 active "s49-claude-code"; 0 hidden revoked)` |
| 6 | `Key 2405b37a-ae47-4ef6-b8ca-46dd9ca6633e revoked.` at 20:09:57, while the agent slept |
| 7 | CALL2: `FAILED with error text: MCP server "archon" rejected the Authorization header in its config (update it, then run /mcp to reconnect)`; the agent did not retry |
| 9 | log: `DELETE /keys/2405b37a-... 200 OK`, then `POST /mcp 401 Unauthorized`; earlier agent calls were `POST /mcp/ 200 OK` (after a `307` to the trailing-slash path) |
| 10 | `launchctl bootout` removed the job; the port was free afterwards |

The agent client reports the server's `401` as a rejected Authorization header, the HTTP status the server logged.

### Terminal wording of the note and the warning

`key create --admin` prints this on stderr, after the metadata (the token itself goes to stdout):

```text
WARNING: Store this token safely — it will not be shown again.
Key created:
  id:         4498c158-8069-461b-9498-e615feb890eb
  namespace:  agent-ops
  label:      s49-agent
  admin:      true
  created_at: 2026-12-21T18:59:01.043641Z
NOTE: an admin key manages keys in every namespace and runs the server-wide admin operations, whatever its --namespace; its searches and ingests stay in its own namespace.
WARNING: this admin key never expires; revoke it with `archon-search key revoke <id>` when the job is done.
```

Judgement: the order reads well and the note says what the key can do. The note (about 170 characters) and the warning (about 107) both wrap on an 80-column terminal but stay readable. The warning prints the literal placeholder `<id>` (the id is in the metadata above it), so an operator copies the id from there. No change is needed.

Result: S49 holds. A real agent on a launchd-managed server is refused with `401` on its next request after the revoke, the default key keeps working, and the note and warning read well.
