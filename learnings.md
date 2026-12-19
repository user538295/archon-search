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
- **[2026-11-10] (×28) xdist/asyncio**: `AsyncMock`; `asyncio.run()`; no MCP xdist group. Fake FastMCP only via `stubbed_fastmcp()`. `/ready` 200 needs warm-up AND validation (S631). No `threading.Barrier` in TestClient tests: one loop deadlocks.
- **[2026-10-12] (×42) warm-up/lifespan**: readiness gates it; x-encoder BEFORE preload; bound BOTH legs+pre-warmup `get_or_load` (S299); cold→`fts_only`; HyDE LLM: budget wrap (S582). Import warms pre-DONE; shutdown cancel→RUNNING (S288).
- **[2026-12-17] (×62) test vacuity**: split `or` asserts; overrides start OPPOSITE. ABSENCE assert needs PRESENCE anchor. caplog filter `archon.search` never matches (logger `archon_search`). `State` data is in `_state`: `vars(state)` guards are vacuous.
- **[2026-10-12] (×21) new column/kwarg**: mirror ALL sites — dataclass, `_row_to_meta`, BOTH meta-write fns, every ctor, `_ROUTING_FIELDS`, `_migrate_<field>()`, catalog, `fake_<method>`. fastembed `cache_dir=get_fastembed_cache_dir()` (S493).
- **[2026-11-02] (×17) CLI HTTP-proxy**: custom `--api-url` probe fail → NOT_RUNNING (S530). Default URL probe fail + service running → STARTING_MSG (c7829cbd). Probe OK but non-usable → NOT_RUNNING (C1-I-16). Distinguish via `_DEFAULT_API_URL`.
- **[2026-08-20] (×12) job-spawning route**: guard→404→create→`transition({QUEUED},RUNNING)` BEFORE `create_task`→track + `add_done_callback`. 409 via persisted `meta.<job>_job_id`, cleared BEFORE `job_store.update(DONE/FAILED)`.
- **[2026-10-31] (×10) LanceDB quirks**: `.limit()` is a scan limit, not sort-then-limit. `merge_insert([..])` replaces the whole row. Missing table → `ValueError`: reads check `list_all_table_names`. `acl=[]` ≠ null. `db.close()` sync.
- **[2026-10-31] (×33) install/wizard**: unprinted doc option→fix CODE; `is_multilingual=False` re-resolves `prof`. Prompts eat input(): assert TEXT. Unmocked `run()` downloads weights: conftest stubs `prewarm.ensure_model`; fake gliner: seed snapshot
- **[2026-10-31] (×17) 3rd-party wiring**: verify params+DICT KEYS on REAL lib. openai/anthropic/hf_hub use `httpx2` ≠ `httpx`: guard BOTH. fastembed: models key `"model"`. ORT>=1.31 hardlinks flake ~5%: macOS retry. Real-model conftest: pop stub
## Plan-Making & Agent Process
- **[2026-12-19] (×237) verify claims/state**: grep-verify every cite AND cited PRECEDENTs. Grep the tasks file for a spike's Notes. Repro vs the ticket's `Version:` tag, not only HEAD (`git worktree`). Re-grep after bulk `replace` — hits twins.
- **[2026-12-19] (×61) subagents**: final text DISCARDED; API death mid-run leaves NOTHING; nested leak to GRANDPARENT. Non-general-purpose lacks SendMessage: idle_notification carries no content — pull result from subagents/agent-<name>-*.jsonl.
- **[2026-11-09] (×29) guards**: allowlist entries STILL match; tests IMPORT `_ENGINE_PATTERN`; deleted file → `git rm`+strike BOTH; bare `xfail` can't fail. Live-skip probe checks response SHAPE. Doc gate: -Backlog/Completed, +README, PERIOD split.
- **[2026-12-17] (×66) doc close-out**: grep WHOLE tree (+`README.md`, `*.toml.example`) for the old string. Error docs cite the FIRST rejecting layer. No `>` amid table rows. Compose override wins. Order: api-ref→catalog→CLAUDE.md→manual.
- **[2026-12-19] (×10) authoring+cutover**: a fix missing from Decisions/mermaid/doc list/`.tsp` is the top defect: sweep all. Shared step: parameterise, never copy; one `assert_never` table = one atomic group. Tool-count pin = code+tests+docs in one task.
- **[2026-11-02] (×24) smoke/container**: Dockerfile ENV pins `PIP_DEFAULT_TIMEOUT`/`PIP_RETRIES`; `-o addopts=`; pair `*_CONFIG`+`*_DATA_DIR`; tmp `DATA_DIR`: symlink `models/`. Run a lane cmd ONCE before gating it (multi-instance e2e: dev-box only).
