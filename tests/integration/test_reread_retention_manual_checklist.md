# Re-reads keep tags and expiry dates: manual checklist (2026-12-31-020)

Run on 2027-01-01, macOS arm64, real models, code from `git archive 50ed1d71` (`new`). Previous code: `git archive 5de0a0d8` (`old`). Result: **all checks passed**; no defect found.

## Setup

`$T` is a fresh temporary directory and `$PORT` a free loopback port. The real `~/.archon-search` is used only for its model cache, and the installed service is not involved.

```bash
mkdir $T/old $T/new && git archive 5de0a0d8 | tar -x -C $T/old && git archive 50ed1d71 | tar -x -C $T/new
(cd $T/old && SETUPTOOLS_SCM_PRETEND_VERSION=27.1.0 uv sync) && (cd $T/new && SETUPTOOLS_SCM_PRETEND_VERSION=27.1.0 uv sync)
mkdir -p $T/data && ln -s ~/.archon-search/models $T/data/models
printf '[maintenance]\ninterval_hours = 0\n\n[backup]\ninterval_hours = 0\n\n[collections]\nwatch = true\n' > $T/data/archon-search.toml
export ARCHON_SEARCH_DATA_DIR=$T/data ARCHON_SEARCH_CONFIG=$T/data/archon-search.toml ARCHON_SEARCH_PORT=$PORT ARCHON_SEARCH_API_KEY=$(openssl rand -hex 32) HF_HUB_OFFLINE=1
```

A server is `<copy>/.venv/bin/archon-search serve`, one at a time; wait for `GET /ready` to answer `"ready":true`. Each data dir and watched folder below is fresh. The folder is added with `POST /collections/`, the tagged files are ingested with `POST /ingest` (`chunk_scopes: ["team-a"]`, `chunk_ttl_seconds`), and the collection default TTL is set to 43200 with `PATCH /collections/{name}`. "State" is the tags of `GET /collections/{name}/documents`, the dates of `GET /collections/{name}/expiring?within_hours=8760` and a `POST /search` with `scope_filter` `team-a`, `team-b` and none. An untagged file is found by every filter by design.

## Upgrade over an existing data dir

Old server: `otters.md` (TTL 10 days) and `basalt.md` (TTL 90 s) tagged, `plain.md` untagged and without a date. Stop it, start the new server on the same data dir.

| Check | Observed | Result |
| --- | --- | --- |
| Nothing changes by starting | tags and dates of all three files are identical | pass |
| `POST /collections/{name}/reindex` | every file is written again; tags and dates identical, `plain.md` stays without a date although the default is now set | pass |
| Edit `otters.md`, the watcher reads it | new text is searchable; tags and date identical | pass |
| `POST /sync` | tags and dates identical | pass |
| Cleanup after the date of `basalt.md` passed (`<new>/.venv/bin/archon-search maintenance run --api-url http://127.0.0.1:$PORT`) | `basalt.md` is gone | pass |
| Reindex, then sync | `basalt.md` is not added back; the others keep tags and dates | pass |

## New data dir

`otters.md` (TTL 10 days) and `basalt.md` (TTL 45 s) tagged, `plain.md` added with the folder.

| Check | Observed | Result |
| --- | --- | --- |
| Reindex | job `DONE`; tags and dates identical; `team-b` finds only the untagged file | pass |
| Watcher, file written in place | new text searchable; tags and dates identical | pass |
| Watcher, atomic save (temporary file renamed over the original) | new text searchable; tags and dates identical | pass |
| `POST /sync` | tags and dates identical | pass |
| Cleanup (`POST /maintenance/trigger`) | `basalt.md` is gone | pass |
| Reindex, sync, server restart, restart with `[database] chunk_size = 128` added to `$T/data/archon-search.toml` (the startup sync reads every file again) | `basalt.md` stays removed; the others keep tags and dates | pass |
| Edit the removed `basalt.md` | the watcher adds it back with tag `team-a` and a date of now + 12 h (the collection default) | pass |
| Removed again (`POST /ingest` with `team-a` and `chunk_ttl_seconds: 5`, wait past the date, `POST /maintenance/trigger`), then only `touch` | a new modification time counts as edited: back with `team-a` and a new default date | pass |
| Removed again (the same three steps), then `POST /ingest` without tags | added with no tags and the default date; reindex and sync keep that | pass |
| `POST /ingest` of the tagged `otters.md` without tags | tags removed, as before: a user's ingest decides | pass |
| Server logs | no `ERROR` or traceback; the only `WARNING` lines about these files are the cleanup notices | pass |

## Cleanup

Every server was stopped and `$T` moved to the trash.
