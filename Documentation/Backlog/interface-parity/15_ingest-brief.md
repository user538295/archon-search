# Feature Brief: S16 Ingest on REST, MCP and CLI

**Story Points:** 13 — estimated 2027-01-01 with /estimate

## Problem

An agent or a command-line user of a remote server cannot add content to the index as text, and loading files follows different rules on REST, MCP and the CLI: which settings exist, whether the server's load limit applies, and which collection receives the content.

## Goal

REST, MCP and the CLI load content by the same rules and offer the same choices. Every loaded record says which interface loaded it.

## Users & Context

Agents on MCP and operators on the CLI who add documents to a collection. The server may run on another machine or in Docker, where it cannot read the caller's files.

## Core Flow

1. The user names a collection and gives one of two things: a file or folder on the server, or prepared text with an identity (`source_path`) for each document.
2. For a folder, the user can narrow the files with a pattern such as `*.md`. The user can also set an expiry and access tags.
3. The system checks the request and refuses it before anything changes, or loads the content.
4. REST and the CLI get a job ticket and follow it. MCP waits and gets one result per file or document.
5. The user sees every file or document that was not added, with the reason.

## In Scope

- One shared ingest implementation in the service layer, used by REST, MCP and the CLI (roadmap principle 1, [Brief 00](./00_service_layer_foundation_brief.md)).
- New MCP tool `ingest_documents` for prepared text. `ingest_file` and `ingest_directory` stay.
- CLI: `ingest --documents <file.json>` (a JSON list of `{text, source_path}`, the REST item shape), an expiry option and an access-tag option.
- Folder pattern (`glob_pattern`, MCP only today) on REST and the CLI.
- MCP ingest obeys the limit on parallel ingests (`[ingest].max_concurrent_tasks`).
- MCP ingest requires a collection name.
- MCP ingest and `add_collection` record `ingested_by` `"mcp"` (roadmap D6).
- `BREAKING.md` entries, user documentation and removal of the two pending S16 parity waivers.

## Out of Scope

- Uploading raw files (PDF, DOCX) from the caller's machine: prepared text only; file upload is its own feature.
- Making MCP ingest answer with a job ticket: roadmap D1 keeps it waiting.
- Rewriting old records that say `"http"`: they cannot be told apart from real REST loads.
- Moving `add_collection` or `reindex` rules beyond what the shared ingest code needs: S17 covers reindex.
- Automatic retry of a prepared-text ingest: there is no file to read again, as today.

## Key Decisions

- **Prepared text on MCP and CLI, no waiver** (owner, 2027-01-01): the CLI and `ingest_file` send only a path, which a remote server cannot read.
- **Folder pattern everywhere** (owner, 2027-01-01): removing it from MCP would take a working feature from agents.
- **MCP requires a collection name** (owner, 2027-01-01): REST does, and content cannot land in the wrong collection by accident. The CLI keeps deriving the name from the path before it calls REST.
- **MCP stays waiting** (roadmap D1): one shared core, and each interface picks how it answers.
- **REST behaviour is the reference** for checks, refusals and error texts, as in earlier slices.
- **Nothing depends on the old value** (roadmap D6 check, 2027-01-01): a search of `archon_search/` found no filter or rule on `ingested_by`.

## Edge Cases & Constraints

- Both a path and prepared text, neither of them, or an empty document list: refused on every interface. Today REST loads the path and silently drops the text, and an empty request ends as a successful job.
- A folder pattern with a single file or with prepared text: refused, not ignored.
- An unsafe folder pattern: refused on all three, by the rule MCP uses today.
- `--documents` needs `--collection`, and cannot be combined with `--path`.
- A `source_path` loaded again replaces that document.
- One document or file over the size limit (`[ingest].max_file_mb`): prepared text is refused as a whole, as REST does; a large file inside a folder is reported in that file's result.
- A request larger than `[server].max_request_body_mb`: refused before it is read.
- The server is at its parallel-ingest limit: MCP answers "busy" (`ingest_busy`), and nothing changes.
- A path that does not exist: MCP answers as REST does.
- The MCP client disconnects: the ingest still runs to the end, as today.
- With `--wait`, a job that finished but skipped some content does not read as a full success.

## Behaviour changes

- MCP: a call without `collection` is refused. Today it writes to the default collection.
- MCP: ingest can answer `ingest_busy`.
- MCP: new records and `add_collection` records say `ingested_by` `"mcp"`.
- REST: a request with both `path` and `documents`, neither, or an empty list is refused.
- REST: new optional `glob_pattern`.

## Open Questions

- Job retries store the request (`ingest_options`). A stored row with a missing or unknown key currently loses its options, so adding `glob_pattern` must not disable retries of jobs saved by an older server.
- Does a REST caller sending `X-Ingested-By: mcp` keep that value? Adding `mcp` to the allowed values accepts it automatically (`server/_ingested_by.py`).
- Where the inline size check and the parallel-ingest limit live, so that REST and MCP share them.
- `pipeline.py` reads an unknown `ingested_by` as `cli` on older servers, so a downgrade relabels `mcp` records (`store.py`, `normalize_ingested_by`).

## Future Iterations

- Upload of raw files from a remote client.

## Recommendation

Build it now: it is the next roadmap step, and it gives remote agents and CLI users a way to add content that only REST has today. The hardest part is one shared core behind a waiting MCP call and a REST job, with the same limits on both. The size and path checks must not weaken when they move.

## References

- **Team plan:** [15_ingest-team-plan.md](./15_ingest-team-plan.md)
- **Roadmap:** [roadmap.md](./roadmap.md), slice S16, decisions D1, D5 and D6.
