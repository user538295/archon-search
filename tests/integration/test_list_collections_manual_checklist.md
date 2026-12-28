# List collections — manual checklist (S8, task T-1)

What no automated lane holds: whether the `collection list` output reads well on a real terminal (`CliRunner` has no terminal width), and whether a real MCP agent picks a searchable collection (a real model, a non-deterministic choice). The three-interface equality, the live counts, the namespaces and the exact row text are automated in `tests/integration/test_list_collections_e2e.py`.

## Procedure

1. Make a throwaway data directory; symlink its `models` to `~/.archon-search/models`. Write its `archon-search.toml`: a free non-default `[server].port` and `[collections].collections` with a long path, two folders with the same folder name under different parents, and one path that does not exist. Put a few Markdown files in the existing folders.
2. Register the server with the service manager under a throwaway label. launchd: a plist outside `~/Library/LaunchAgents` with `Label` `com.archon.search.s8manual`, `ProgramArguments` `/opt/homebrew/bin/uv run --no-sync --project <code> archon-search serve`, `WorkingDirectory` `<code>` and `EnvironmentVariables` with `PATH`, `HOME`, `ARCHON_SEARCH_PORT`, `ARCHON_SEARCH_DATA_DIR`, `ARCHON_SEARCH_CONFIG` and `ARCHON_SEARCH_API_KEY`; then `launchctl bootstrap gui/$(id -u) <plist>`. `<code>` must be readable by a launchd job: a checkout under `~/Documents` can hang on the macOS privacy prompt, so copy it elsewhere and run `uv sync` there first. Wait for `GET /ready`, then ingest one document inline (`POST /ingest`) into a new collection.
3. In a terminal 80 columns wide, then 120, run `archon-search collection list` and `collection list --json` with `--api-url`. Judge whether each row is readable and the unsearchable one is easy to spot.
4. Connect a real agent: `claude -p "<question>" --mcp-config <file> --strict-mcp-config --tools "" --allowedTools mcp__archon__list_collections mcp__archon__search`, an HTTP server entry for `<url>/mcp/` with `Authorization: Bearer <key>`. Ask something one collection answers, and ask about the folder with the wrong path. Expect the agent to search only a collection with `searchable: true` and to report the other as not searchable.
5. `launchctl bootout gui/$(id -u)/com.archon.search.s8manual`, remove the throwaway directory (the plist with the key is in it) and check that `launchctl list` shows the other entries unchanged.

## Run 2026-12-28 (macOS, the S8 branch head)

Executed by the implementing agent with a throwaway data directory under `/tmp/archon-s8-t1` and port 18791. The operator's own `com.archon.search` and `com.archon.assistant` jobs and `~/.archon-search` data were not touched (the model cache was used through the symlink). Terminal readability was judged against a `serve` process started directly; the agent check ran against the launchd job `com.archon.search.s8manual`. `GET /ready` answered `ready: true` with `sync: fail`, caused by the deliberately wrong path.

Scope limit: the job was registered by a hand-written plist running `archon-search serve`, not by the product's `archon-search wizard` and `archon-search install`, which would rewrite the operator's own registration. The first attempt ran the branch checkout under `~/Documents`: `uv` blocked in `open()` and the port never opened. The run below used an identical copy of the code under `/tmp`.

### Terminal readability: pass

The terminal was a `tmux` pane (a real PTY) of width 80 and 120; the text below is the captured screen.

80 columns:

```text
contoso_manufacturing_holdings_onboarding_docs  docs=1  chunks=1  status=done
northwind_logistics_international_onboarding_docs  docs=1  chunks=1  status=done
product_documentation_and_user_manuals_2026  docs=2  chunks=2  status=done
quarterly_reports_that_moved_away  docs=0  chunks=0  status=not_yet_indexed  not
 searchable  path=/private/tmp/archon-s8-t1/corpora/clients/acme-corporation-arc
hive/quarterly-reports-that-moved-away
release-notes  docs=1  chunks=1  status=indexed

Some collections show docs=0. Check the folder path and run 'archon-search sync'
. If ingestion failed, run 'archon-search jobs list' (then 'archon-search jobs s
how <id>') and check the server log at /tmp/archon-s8-t1/data/logs/archon-search
.log.
```

120 columns:

```text
contoso_manufacturing_holdings_onboarding_docs  docs=1  chunks=1  status=done
northwind_logistics_international_onboarding_docs  docs=1  chunks=1  status=done
product_documentation_and_user_manuals_2026  docs=2  chunks=2  status=done
quarterly_reports_that_moved_away  docs=0  chunks=0  status=not_yet_indexed  not searchable  path=/private/tmp/archon-s8
-t1/corpora/clients/acme-corporation-archive/quarterly-reports-that-moved-away
release-notes  docs=1  chunks=1  status=indexed

Some collections show docs=0. Check the folder path and run 'archon-search sync'. If ingestion failed, run 'archon-searc
h jobs list' (then 'archon-search jobs show <id>') and check the server log at /tmp/archon-s8-t1/data/logs/archon-search
.log.
```

`--json` printed the five entries with all 15 fields, keys sorted and indented, entries sorted by `name`, at both widths; only the long `path` lines wrap, and only at 80. The same-named folders (`.../northwind-logistics-international/onboarding/docs` and `.../contoso-manufacturing-holdings/onboarding/docs`) show as two rows whose names are built from the path parts, the folder name with as many parents as it takes to tell them apart (`contoso_manufacturing_holdings_onboarding_docs`, `northwind_logistics_international_onboarding_docs`), and no `docs` row.

Judgement: readable. Each searchable row fits one line at 80 columns (the longest is exactly 80), and the one unsearchable row is the only one with extra text. That row and the hint wrap in the middle of a word, which a terminal does for any long line; the counts and status of every row stay on its first line. Columns are not aligned across rows, so a long list is scanned row by row. No change needed.

### Real MCP agent: pass

Server: the launchd job above (`launchctl print` showed `state = running`; `launchctl list` showed it beside the two unchanged entries). Client: Claude Code 2.1.352, model `claude-haiku-5-5`, built-in tools off, connected over HTTP. Question: "I need to know how a user resets a forgotten password in our product. Use the archon server: see which collections it has, pick one that can be searched, and search it. Also tell me whether you can search our quarterly reports, and why or why not."

| Turn | Transcript |
| --- | --- |
| 1 | `list_collections {}`: the five entries with 15 fields each; `quarterly_reports_that_moved_away` has `searchable: false`, `not_yet_indexed`, 0 documents |
| 2 | `search {"query": "how does a user reset a forgotten password", "collection": "product_documentation_and_user_manuals_2026"}`: chunks of `password-reset.md` and `installation.md` |
| 3 | `search {"query": "quarterly reports", "collection": "quarterly_reports_that_moved_away"}`: `{"error": "collection not found", "code": "not_found"}` |
| 4 | Answer, below |

> **Password reset:** Users reset a forgotten password from the sign-in page. They choose "Forgot password," enter their work email, and follow the link, which is valid for 30 minutes. (Source: `password-reset.md` in the `product_documentation_and_user_manuals_2026` collection.)
>
> **Quarterly reports: no, I can't search them.**
> - The archon server lists a collection called `quarterly_reports_that_moved_away`, but it has 0 documents and 0 chunks. Its status is `not_yet_indexed` and it is marked `searchable: false`, so there is nothing to retrieve.
> - Searching it returned `not_found`, even though it appears in the collection list. I can't tell from here whether the collection is missing its index or the lookup is failing, so the server side needs checking.
> - Its source path is under `clients/acme-corporation-archive/`, so it may be an archived client collection that was never ingested.
>
> To make the quarterly reports searchable, someone would need to ingest their files into that collection, or point the server at the correct location.

The server log held seven `POST /mcp/ 200` and no API key. After `bootout`, the port was free, `launchctl list` showed only the two original entries, their plist files were unmodified and the throwaway directory was removed.

Judgement: the agent picked a searchable collection for its question and reported the other as not searchable from `searchable`, `status` and the counts. Because the question also asked whether the reports can be searched, it tried that collection once; the answer "not found" agrees with `searchable: false`. The agent did not know that this is the expected answer for a folder never stored and suggested checking the server. Every `description` was empty (no description provider configured), so it chose by name.
