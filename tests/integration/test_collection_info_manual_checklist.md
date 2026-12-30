# Collection info — manual checklist (S9)

What no automated lane holds: whether the `collection info` rows read well on a real terminal (`CliRunner` has no terminal width). The row text per kind of collection and the rejected key are automated in `tests/integration/test_collection_info_e2e.py`.

## Terminal readability (task T-3)

### Procedure

1. Make a throwaway data directory outside `~/Documents`; symlink its `models` to `~/.archon-search/models`. Write its `archon-search.toml`: a free non-default `[server].port` and `[collections].collections` with two long folder paths, one with a Markdown file and one that does not exist.
2. Start `uv run --no-sync archon-search serve` with `ARCHON_SEARCH_DATA_DIR`, `ARCHON_SEARCH_CONFIG` and `ARCHON_SEARCH_API_KEY` set; wait for `GET /ready`. Ingest one document inline (`POST /ingest`) into a new collection and set the folder collection's description (`PUT /collections/{name}/description`).
3. In a terminal 80 columns wide, then 120, run `archon-search collection info <name> --api-url <url>` for the three collections. Judge whether the rows with a long path are readable.
4. Run `collection info` once with a wrong key. Stop the server.

### Run 2026-12-30 (macOS, branch `s9-t3` on a53a0dd7): pass

Data directory `/tmp/archon-s9-t3/data`, port 18794. The terminal was a `tmux` pane (a real PTY, `stty size` printed `200 80` and `200 120`); the text below is the captured screen. Of `~/.archon-search`, only the model cache was used, through the symlink. `GET /ready` answered `ready: true` with `sync: fail`, caused by the missing folder.

80 columns, the searchable folder collection:

```text
name: engineering_handbook_and_onboarding_documentation
description: Engineering handbook: onboarding, password reset and account recove
ry procedures for new staff.
description_source: manual
description_status: ok
namespace: default
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/en
gineering-handbook-and-onboarding-documentation
status: done
searchable: True
doc_count: 1
chunk_count: 1
active_embedding_model: BAAI/bge-small-en-v1.5
needs_reindex: False
last_indexed: 2026-12-30T17:09:54.733879+00:00
last_described: 2026-12-30T17:10:00.466393+00:00
default_ttl_seconds: None
schema_version: 1
centroid_present: True
acl_protected_count: 0
acl_open_count: 1
--- exit=0
```

80 columns, the missing folder, then the direct-ingest collection (no `path` row):

```text
name: quarterly_reports_that_were_moved_elsewhere
namespace: default
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/qu
arterly-reports-that-were-moved-elsewhere
status: not_yet_indexed
searchable: False
doc_count: 0
chunk_count: 0
active_embedding_model: BAAI/bge-small-en-v1.5
needs_reindex: False
last_indexed: never
default_ttl_seconds: None
schema_version: 0
centroid_present: False
acl_protected_count: 0
acl_open_count: 0
--- exit=0
name: direct-notes
namespace: default
status: indexed
searchable: True
doc_count: 1
chunk_count: 1
active_embedding_model: BAAI/bge-small-en-v1.5
needs_reindex: False
last_indexed: 2026-12-30T17:09:55.902847+00:00
default_ttl_seconds: None
schema_version: 1
centroid_present: True
acl_protected_count: 0
acl_open_count: 1
--- exit=0
```

120 columns printed the same rows with exit 0 for all three; only the two `path` rows wrap:

```text
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/engineering-handbook-and-onboarding-docume
ntation
path: /private/tmp/archon-s9-t3/corpora/clients/acme-corporation-archive/2026/quarterly-reports-that-were-moved-elsewher
e
```

Wrong key: exit 1, nothing on stdout, one stderr line: `Error: the server rejected the API key. Check --api-key, ARCHON_SEARCH_API_KEY or the key file.`

Judgement: readable. Each value is on its own `key: value` row; a long path or description wraps to a second line without a key prefix, so it is clearly a continuation, and `status` and `searchable` follow `path` directly, which puts the reason and the path side by side. The terminal wraps in the middle of a word, as for any long line. No change needed. After the run the server was stopped and port 18794 was free.
