# Learnings

Hard cap: under 30 lines, under 256 chars per line. Long-form detail: `learnings-archive.md` (grep it, never read whole).

## What Has Failed
- **[2026-11-10] (×64) pytest OOM/memory RCA**: rules: `tests/CLAUDE.md`. Never pytest a `tests/eval/corpus` path (.pyc breaks the corpus loader: 54 eval fails). Rotating timing fail = contention; failure-path budget 5s→30s. Leaks: archive.
- **[2026-10-12] (×2) release-path CI**: GH caches are ref-scoped — a tag run reads its own tag or `main` only, and nothing runs on `main` here, so a release cache step never hits, only evicts the PR gate's. Autouse function fixtures beat module env.
- **[2026-11-01] (×2) LLM sizing (manual runs)**: count on the REAL server (digits, emoji, chat framing); hold back the CALLER's own `max_output_tokens`; slacks: llama.cpp join 4, Ollama framing 64 (before the margin); thinking needs headroom.
- **[2026-11-08] (×3) request lifetime**: abort of /search or MCP must cancel the provider call; bind MCP sessions to credential. Unraisable flake: `-p tests._gc_each_test_plugin` names the leaker; end startup probes before a fake provider exits (be25).
## What Has Worked
- **[2026-10-21] (×142) briefs**: failing repro FIRST; fix at guard layer. Re-filed → `<name>-reopened.md`. Same symptom as a sibling S-report (S40=S27)? Check its fix first. Non-disk `source_path` writer needs a `_run_orphan_cleanup` exemption.
- **[2026-10-31] (×6) brief refinement**: grep every "reuse X from Y" claim. Deleting a feature strands wire fields (`provider_notes`) and error classes only it raised (grep `raise`); narrowing a protocol ripples to its probe. Log-scan guards: `ast`.
- **[2026-10-21] (×34) new field/pin**: dataclass + `_apply_toml` + coerce + snapshots. `body.filters`-only flag drops top-level — add top-level OR nested (S274). "or warning" branch can test UNBUILT code; build it, `_GRAMMAR_LOGGED` global restore.
- **[2026-12-28] (×29) xdist/asyncio**: `AsyncMock`; `asyncio.run()`; fake FastMCP via `stubbed_fastmcp()`. `/ready` 200 needs warm-up AND validation. No `threading.Barrier` with TestClient. Race pins: `_parked_lock.parked_waiters`.
- **[2026-10-12] (×42) warm-up/lifespan**: readiness gates it; x-encoder BEFORE preload; bound BOTH legs+pre-warmup `get_or_load` (S299); cold→`fts_only`; HyDE LLM: budget wrap (S582). Import warms pre-DONE; shutdown cancel→RUNNING (S288).
- **[2026-12-28] (×64) test vacuity**: split `or`; overrides start OPPOSITE; ABSENCE needs PRESENCE. Real file names (`.indexing_state.json`). Logger `archon_search`, `State._data` is `_state`. Name-record tests: nonexistent folder, tmp `db_path`.
- **[2026-12-28] (×22) new column/kwarg**: mirror ALL sites — dataclass, `_row_to_meta`, BOTH meta-write fns, every ctor, `_ROUTING_FIELDS`, `_migrate_<field>()`, catalog, `fake_<method>`. fastembed `cache_dir=get_fastembed_cache_dir()` (S493).
- **[2026-12-21] (×18) CLI HTTP-proxy**: custom `--api-url` probe fail → NOT_RUNNING (S530). Default URL probe fail + service running → STARTING_MSG (c7829cbd). Probe OK but non-usable → NOT_RUNNING (C1-I-16). Distinguish via `_DEFAULT_API_URL`.
- **[2026-08-20] (×12) job-spawning route**: guard→404→create→`transition({QUEUED},RUNNING)` BEFORE `create_task`→track + `add_done_callback`. 409 via persisted `meta.<job>_job_id`, cleared BEFORE `job_store.update(DONE/FAILED)`.
- **[2026-10-31] (×10) LanceDB quirks**: `.limit()` is a scan limit, not sort-then-limit. `merge_insert([..])` replaces the whole row. Missing table → `ValueError`: reads check `list_all_table_names`. `acl=[]` ≠ null. `db.close()` sync.
- **[2026-10-31] (×33) install/wizard**: unprinted doc option→fix CODE; `is_multilingual=False` re-resolves `prof`. Prompts eat input(): assert TEXT. Unmocked `run()` downloads weights: conftest stubs `prewarm.ensure_model`; fake gliner: seed snapshot
- **[2026-10-31] (×17) 3rd-party wiring**: verify params+DICT KEYS on REAL lib. openai/anthropic/hf_hub use `httpx2` ≠ `httpx`: guard BOTH. fastembed: models key `"model"`. ORT>=1.31 hardlinks flake ~5%: macOS retry. Real-model conftest: pop stub
## Plan-Making & Agent Process
- **[2026-12-28] (×239) verify claims/state**: grep-verify EVERY cite and precedent; grep tasks file for spike Notes. Repro at the ticket's `Version:` tag too. Re-grep bulk `replace`. A check before a write: re-validate inside the lock/writer.
- **[2026-12-28] (×64) subagents**: final text DISCARDED; a 429 leaves partial edits (`git status`). ONE owner per file, pytest only via `flock`. Worktrees: `cd` per bash call; run the suite after EVERY merge (moved helpers break).
- **[2026-12-28] (×31) guards**: allowlists STILL match; new `BREAKING.md` heading needs an index row; deleted file → `git rm`; bare `xfail` can't fail. Update openapi snapshots ALONE, rerun without the flag. Doc gate: -Backlog/Completed, +README.
- **[2026-12-28] (×68) doc close-out**: grep WHOLE tree (+`README.md`, `*.toml.example`) for the old string. Error docs cite the FIRST rejecting layer. No `>` amid table rows. Compose override wins. Order: api-ref→catalog→CLAUDE.md→manual.
- **[2026-12-28] (×12) authoring+cutover**: a fix missing from Decisions/mermaid/doc list/`.tsp` is the top defect: sweep all. Shared step: parameterise, never copy; one `assert_never` table = one atomic group. Tool-count pin = code+tests+docs, one task.
- **[2026-12-28] (×26) smoke/container**: pin `PIP_DEFAULT_TIMEOUT`/`PIP_RETRIES`; `-o addopts=`; pair `*_CONFIG`+`*_DATA_DIR`; tmp `DATA_DIR`: symlink `models/`. launchd code under `~/Documents` can hang: copy out. Run a lane once before gating.
