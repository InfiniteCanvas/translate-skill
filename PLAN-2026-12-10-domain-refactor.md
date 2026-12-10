# PLAN: Domain-Package Refactor of the Translation Skill

- **Date:** 2026-12-10
- **Ledger:** `AUDIT-2026-12-10-domain-refactor.md` (opened at P1)
- **Spec:** `docs/superpowers/specs/2026-12-10-domain-refactor-design.md` (approved; amended in this commit for the deviations recorded in §8)
- **Migration required:** **No.** This reorganizes `scripts/` internals only. Project data shapes, the CLI surface, exit codes, and `assets/templates/` are unchanged, so nothing resolves differently for any project. `scripts/migrations/` is frozen.

---

## 0. Pinned functional goal (round-invariant; every audit tests against this)

> Reorganize the novel-translator skill's code into one package per multi-module
> domain, consolidate exact-duplicate helpers, and decompose the monolith
> functions, with **zero behavior change**: the CLI surface stays byte-identical
> (`cli.md` regenerates to the committed bytes; exit codes and console markers
> unchanged), project data shapes stay unchanged (no new migration; migrations
> frozen; templates untouched), stage order / state transitions / retry-patch
> budgets / log-event shapes / deterministic chunk packing are preserved, the
> full test suite is green in every phase's isolated checkout on repeated runs,
> no compatibility shims remain (old module paths disappear; every caller
> including tests moves), and repo conventions hold (docstrings only, doc
> mirrors updated in the same phase, verification loop per AGENTS.md).

**Success condition (decidable):**

1. `uv run <checkout>/tests/run_all.py` exits 0 with every suite reporting a
   non-zero check count, on at least two consecutive runs per phase.
2. `uv run <checkout>/novel-translator/scripts/gen_cli_doc.py --check` reports
   no diff (cli.md byte-identical).
3. `python workflows/check_isolation.py --verify --repo D:/Repos/vibed/translate-skill`
   exits 0 at every phase boundary.
4. `uv run <checkout>/novel-translator/scripts/calibrate_speech.py --help` exits
   0. This tool imports `lib.findings` and is NOT exercised by any run_all
   suite, so its import is smoke-checked explicitly in the phase that moves
   findings (D3).
5. No production or test import resolves to a deleted module file, and no swap
   target is stale. The decidable evidence is the green gate plus import smoke
   checks (`calibrate_speech.py --help`, and `python -c "import translate"` in
   the checkout, which exercises the whole import graph). The grep sweep for
   retired paths (§3.6) is a secondary aid only: it cannot distinguish a valid
   facade import from a stale one, so it never decides this condition alone.
6. Every swapped name in §4 resolves to its pinned lookup module, and every
   production caller under test imports that same object (seam-integrity lens).
7. The final domain map (§3) exists on main after ff merge; no prose `#`
   comments in scripts/tests beyond the permitted constructs (shebang, PEP 723
   block, `# type: ignore`, `# noqa`).

---

## 1. Goals & Non-Goals

**Goals:** the domain map; decomposition of the four monoliths
(`pipeline.py`, `translate.py`, `logdashboard.py`, `client.py`);
consolidation of verified-identical helpers; tests migrated in lockstep; doc
mirrors current in every phase.

**Non-Goals:** CLI surface changes; project data-shape changes; new migrations;
editing shipped templates/assets; touching migration code; root-level repo
tidying; performance work; provider-routing changes; rewriting
`calibrate_speech.py` / `gen_cli_doc.py` internals beyond their import lines.

---

## 2. Global constraints (every task inherits these)

- **Comments:** no prose `#` comments in `scripts/**.py` or `tests/**.py`.
  Docstrings only. Permitted constructs: line-1 shebang, PEP 723
  `# /// script` block, `# type: ignore[...]`, `# noqa`. An integration suite
  may keep a module docstring stating what the SUITE covers; never comment an
  individual test or a unit-test file.
- **Seam rule (the hinge):** every name a test swaps has exactly ONE lookup
  module — the defining submodule. Production callers import that submodule as
  an object (`from lib.X import Y` then `Y.name(...)`) and call through it.
  Never name-import a swapped function (`from lib.X.Y import name`) and never
  call it through the package facade. Tests swap the same object the caller
  imports. §4 pins the lookup module for every swapped name. A caller left on
  the facade while its test swaps the submodule is a silently vacuous test —
  the seam-integrity audit lens exists to catch exactly this.
- **Facade rule:** each package `__init__.py` re-exports the domain's public
  names for import convenience and to document the API. Facades are NOT call
  sites for swapped names and NOT shims for old paths. Old module files are
  deleted, not kept as re-export stubs.
- **Frozen:** `scripts/migrations/**` (v001–v021, common.py, __init__.py) and
  `assets/templates/**`, `assets/styles/**`, `assets/catalogues/**`.
  `lib/characters.py` stays flat because frozen v021 imports `lib.characters`.
- **Flat remainders:** `config.py`, `project.py`, `errors.py`,
  `characters.py`, `replace.py`, `vcs.py` keep their paths.
- **Doc mirrors:** any phase that moves a module updates the doc mirrors that
  name it (`references/file-formats.md`, `SKILL.md`, `README.md`,
  `references/maintenance.md`, `references/ingestion.md`) in the same phase.
  `references/cli.md` must NOT change (parser identical); test_cli_doc enforces.
- **Gate discipline:** the implementer NEVER runs the gates; the orchestrator
  runs them live in the checkout and branches on exit codes. Fix cap 5 per
  dynamic round. Never weaken or skip a test to make it pass.
- **Behavior over DRY:** consolidate only helpers verified semantically
  identical; any difference keeps them domain-local.

---

## 3. Target file map and function mappings

### 3.1 Tree

```
scripts/
  translate.py            # entry: bootstrap, CliError/_fail, _build_parser,
                          # resolve_project_dir, main()
  gen_cli_doc.py          # unchanged (imports translate)
  calibrate_speech.py     # import line: from lib.review import findings
  lib/
    config.py project.py errors.py characters.py replace.py vcs.py   # flat
    text.py               # NEW: verified-identical text helpers
    commands/             # __init__ support init run glossary review verify
                          # notes voice status logs build maintenance
    pipeline/             # __init__ chapter context stages state templates
                          # chunking patching growth schemas events chat util
    llm/                  # __init__ core retry openai_backend anthropic_backend
                          # probe extract errors consensus
    glossary/             # __init__ store balance verify
    review/               # __init__ glossary notes fix findings
    notes/                # __init__ tn recheck
    story/                # __init__ recap profile styles
    ebook/                # __init__ epub cover assemble autobuild
    logs/                 # __init__ logger report shared
      dashboard/          # __init__ collect render
    migrations/           # FROZEN
```

### 3.2 pipeline.py -> pipeline/ (every function mapped)

| Target | Functions (source line) |
|---|---|
| chat.py | `_chat` (1644) |
| util.py | `_cfg_value` (445), `_is_count` (1600), `parse_range` (370), `_entry_number` (335), `_entry_keys` (339), `_name_matches` (362) |
| state.py | `STATE_VERSION`, `_state_path` (415), `load_state` (419), `save_state` (436) |
| templates.py | `_lang_name` (297), `fill` (304), `_shipped_revisions` (616), `_is_shipped_leftover` (637), `_load_template` (651), `background_section` (539), `_neighbor_body` (554), `build_neighbor_section` (565), `_feedback_section` (504) |
| chunking.py | `_TOKEN_CAP_WARNED`, `_line_output_cost` (1136), `_escalated_cap` (1155), `_note_token_cap` (1178), `_check_translator_caps` (1196), `_pack_chunks` (1241), `_response_cut` (1297), `_cited_lines` (1322), `_translator_pack_cap` (1344), `_patch_output_estimate` (1352), `_patch_max_tokens` (1360), `_patching_disabled` (1367) |
| patching.py | `_norm_label` (1375), `_select_patch_targets` (1380), `_build_patch_windows` (1473), `_render_patch_windows` (1507), `_issue_text` (1531), `_issues_feedback` (1537), `_render_patch_issues` (1546), `_check_patch_response` (1557), `_valid_patch_job` (1605), `_patch_speech_section` (1625), `PATCH_ESCALATION_REASONS` |
| growth.py | `_apply_glossary_proposal` (685), `pending_context_terms` (838), `glossary_context_context` (850), `_pending_terms_block` (881), `apply_contexts` (906), `expand_glossary_terms` (937), `glossary_expand_context` (1002), `_cleanup_drift_signals` (1036), `_apply_pending_cleanup` (1114), `_investigate_glossary_rejection` (1722), `_glossary_terms_snapshot` (1788), `_save_glossary_changes` (1797), `_record_term_declines` (1837), `_contested_term` (1864), `_handle_overbind` (1897) |
| schemas.py | `TRANSLATION_SCHEMA`, `TERMS_SCHEMA`, `CHARACTER_UPDATE_SCHEMA`, `NOTES_SCHEMA`, and every other `*_SCHEMA` constant |
| events.py | `_log_chapter_start` (1708), `_log_chapter_end` (1963), `_notes_report_line` (1667) |
| chapter.py | `run_chapter` (1995), `_run_chapter` (2032), `run_range` (3016), `_chapter_subject` (3008), `STAGES`, `_STAGE_IDX` |
| context.py (D5) | `ChapterRun` class — the closures of `_run_chapter` become methods (§5 D5) |
| stages.py (D5) | one function per stage extracted from `_run_chapter` (§5 D5) |
| __init__.py | facade re-export: `run_chapter`, `run_range`, `parse_range`, `STAGES`, `PipelineError` (from lib.errors), `STATE_VERSION` |

`_check_refusal_rate` (471) moves to stages.py with the TRANSLATE/VALIDATE
body in D5; until D5 it lives in chapter.py alongside `_run_chapter`.

### 3.3 client.py -> llm/ (every function mapped)

| Target | Functions (source line) |
|---|---|
| errors.py | `LLMError` (40), `LLMFatal` (44), `LLMExhausted` (66) |
| retry.py | `_DEFAULT_RETRY` (28), `ZAI_FATAL_CODES`, `_fatal_code` (125), `_status_fatal_code` (152), `_error_text` (168), `_header_text` (187), `_retry_after_seconds` (200), `_wait_seconds` (261) |
| core.py | `_OPENAI_PROTOCOL`, `_ANTHROPIC_PROTOCOL`, `chat` (583), `_resolve_cap` (542), `_v1_url` (286), `_resolved_api_key` (300), `auth_headers` (310), `_bearer_key` (319), `_MODEL_CACHE` |
| openai_backend.py | `import openai`, `import time`, `_openai_client` (325), `_openai_auth_extra` (353), `_usage_dict` (367), `_chat_openai` (659) |
| anthropic_backend.py | `import anthropic`, `import time`, `_anthropic_client` (340), `_anthropic_auth_extra` (360), `_anthropic_meta_usage` (381), `_normalize_anthropic_usage` (386), `_chat_anthropic` (918) |
| probe.py | `resolve_model` (399), `probe` (450) |
| extract.py | `_strip_fences` (1140), `_matching_span` (1149), `extract_json` (1178) |
| consensus.py | whole `lib/consensus.py`: `_resolve_template`, `_model_label`, `_trace_hook`, `_log_fatal`, `chat`, `_ACTIVE_FANS` |
| __init__.py | facade re-export: `chat`, `probe`, `resolve_model`, `extract_json`, `auth_headers`, `LLMError`, `LLMFatal`, `LLMExhausted` |

`_oneline` (179) moves to `lib/text.py` (verified identical to
`characters._oneline`; see §5 D1). `core.chat` looks up `retry._DEFAULT_RETRY`
and dispatches to `openai_backend._chat_openai` / `anthropic_backend._chat_anthropic`
through those module objects. Each backend sleeps via its OWN `time` binding
(openai sleeps at source 793/849; anthropic at 1037/1084).

### 3.4 logdashboard.py -> logs/ (every function mapped)

| Target | Functions (source line) |
|---|---|
| logs/shared.py | `_esc` (99), `_usage_tokens` (145), `read_jsonl` (unifies `_rows` 77, logreport.`_read_jsonl` 50, translate.`_log_jsonl` 2459) |
| dashboard/collect.py | `_num` (108), `_fmt_duration` (116), `_fmt_count` (129), `_sort_key` (137), `_tier1` (156), `_chapter_buckets` (169), `_index_runs` (184), `_stage_spans` (226), `_gates` (264), `_patches` (282), `_latest_run_file` (302), `_strip_fence` (339), `_parse_body` (359), `_json_array_of_i_t` (403), `_collect_calls` (457), `_calls` (578), `_degraded` (605), `_project_runs` (612), `_epub` (634), `_epub_blocks` (658), `_meta` (682), `collect` (709) |
| dashboard/render.py | `_asset` (905), `_stamp` (923), `_stage_colours` (938), `_figure` (943), `_masthead` (949), `_ledger` (979), `_chapter_tokens` (1066), `_tip_text` (1074), `_ledger_body` (1086), `_run_tokens` (1150), `_chips` (1158), `_token_table` (1177), `_model_table` (1197), `_patch_summary` (1216), `_health` (1239), `_runs_table` (1286), `_encode_blob` (1304), `key_task` (1325), `_ledger_blob` (1337), `_call_ledger` (1386), `_unpaired_events` (1488), `_section` (1513), `render` (1519) |
| dashboard/__init__.py | `_write_page` (1602), `_write_json` (1636), `write_dashboard` (1650), `refresh` (1680) |
| logs/logger.py | whole `lib/logger.py` (incl. `_run_path`, `_resolve_flags`) |
| logs/report.py | whole `lib/logreport.py`; its `_esc`/`_usage_tokens`/`_read_jsonl` replaced by `shared` imports |
| logs/__init__.py | facade re-export: `log_event`, `index_line`, `write_full_report`, `write_dashboard`, `refresh` |

`_strip_fence` (dashboard) and `_strip_fences` (client/extract) are NOT merged
unless verified identical (§5 D1 case-by-case); default keeps them separate.

### 3.5 translate.py -> commands/ + entry (every function mapped)

Entry keeps: bootstrap (1–72), `CliError` (73), `_fail` (77),
`_build_parser` (2142–2447), `resolve_project_dir` (2447), `main` (2718),
`SCRIPT_DIR`.

| Target | Functions (source line) |
|---|---|
| commands/support.py | `SKILL_ROOT`, `ASSETS_DIR`, `CATALOGUES_DIR`, `TEMPLATES_SRC_DIR`, `MARK_STATUSES`, `_run_start` (81), `_run_end` (106), `_load_config` (129), `_load_manifest` (138), `_probe_glossary` (147), `_load_config_lenient` (156), `_load_config_for_migrate` (177), `_maybe_autobuild` (197), `_load_novel_info` (225), `_confirm_template_refresh` (787) |
| commands/init.py | `cmd_init` (279), `cmd_sync` (513), `_report_repairs` (559), `cmd_sync_config` (604), `cmd_seed` (738), `cmd_migrate` (805) |
| commands/run.py | `cmd_translate` (1016), `cmd_retry` (1055), `cmd_mark` (1108) |
| commands/glossary.py | `cmd_glossary` (1571), `cmd_glossary_expand` (1590), `cmd_glossary_context` (1660), `_flip_confirmed` (1740), `_chapters_with_term` (1761), `_run_cascade_verify` (1790), `_cmd_glossary_replace` (1874), `_cmd_glossary_set` (1912), `_cmd_glossary_merge` (1970), `_cmd_glossary_retire` (2004), `_cmd_glossary_search` (2022), `_cmd_glossary_count` (2073) |
| commands/review.py | `cmd_review_fix` (1296), `cmd_review_notes` (1419), `cmd_review` (1442) |
| commands/verify.py | `cmd_verify` (1203) |
| commands/notes.py | `cmd_tn` (1129), `cmd_recap` (1157) |
| commands/voice.py | `cmd_profile` (883), `cmd_styles` (923) |
| commands/status.py | `cmd_status` (935), `_report_completeness` (571), `_report_ignored_chapters` (261) |
| commands/logs.py | `cmd_logs` (2572), `_known_run_ids` (2478), `_select_run` (2537), `_chapter_run_ids` (2554), `_chapter_range` (2667), `_collect_events` (2672), `_printable` (2694), `_describe` (2701); `_log_jsonl` (2459) replaced by `logs.shared.read_jsonl` |
| commands/build.py | `cmd_build_epub` (2119) |
| commands/maintenance.py | `cmd_ping` (700), `_ping_err` (652), `_ping_key` (657), `_ping_one` (665), `cmd_util` (1547), `_print_replacement` (239) |
| commands/__init__.py | facade re-export of the `cmd_*` names |

`main()` exception wiring after the move: catch `errors.PipelineError`
(`from lib import errors`), `llm_errors.LLMFatal/LLMExhausted/LLMError`
(`from lib.llm import errors as llm_errors`), and read `consensus._ACTIVE_FANS`
(`from lib.llm import consensus`). The 27 `set_defaults(func=...)` sites wire
through the owning command submodule object (e.g.
`from lib.commands import status; p.set_defaults(func=status.cmd_status)`) so a
swap on that module before `main()` builds the parser takes effect.

### 3.6 Whole-file moves (D3) and retired paths

| Old file | New file |
|---|---|
| lib/glossary.py | lib/glossary/store.py |
| lib/balance.py | lib/glossary/balance.py |
| lib/verify.py | lib/glossary/verify.py |
| lib/review.py | lib/review/glossary.py |
| lib/review_notes.py | lib/review/notes.py |
| lib/fix.py | lib/review/fix.py |
| lib/findings.py | lib/review/findings.py |
| lib/tn.py | lib/notes/tn.py |
| lib/tn_recheck.py | lib/notes/recheck.py |
| lib/story.py | lib/story/recap.py |
| lib/profile.py | lib/story/profile.py |
| lib/styles.py | lib/story/styles.py |
| lib/epub.py | lib/ebook/epub.py |
| lib/cover.py | lib/ebook/cover.py |
| lib/assemble.py | lib/ebook/assemble.py |
| lib/autobuild.py | lib/ebook/autobuild.py |
| lib/logger.py | lib/logs/logger.py |
| lib/logreport.py | lib/logs/report.py |
| lib/consensus.py | lib/llm/consensus.py |

Retired module files (deleted, no stubs): pipeline.py, client.py,
logdashboard.py, consensus.py, glossary.py, balance.py, verify.py, review.py,
review_notes.py, fix.py, findings.py, tn.py, tn_recheck.py, story.py, profile.py,
styles.py, epub.py, cover.py, assemble.py, autobuild.py, logger.py, logreport.py.
The success-condition grep sweep (§0.5) targets name-imports of these deleted
files and stale swap targets; package imports (`from lib import glossary`)
remain valid via facades.

---

## 4. Seam migration table (lookup module per swapped name)

Rule: tests import the NEW lookup module as an object and swap the attribute on
it; the production caller under test imports that same object. Suites listed
are the ones carrying the swap (288 sites total).

| Swapped name | Old lookup | New lookup | Suites |
|---|---|---|---|
| `_chat` | pipeline | pipeline.chat | characters_flow, cleanup_flow, chunking, glossary_concurrent_edit, glossary_count, neighbor_context, overbind_autofix, patch_flow, pipeline_log_events, retry_feedback, speech_gate |
| `save_state` | pipeline | pipeline.state | patch_flow |
| `_select_patch_targets` | pipeline | pipeline.patching | patch_flow |
| `_TOKEN_CAP_WARNED` | pipeline | pipeline.chunking | cleanup_flow |
| `run_chapter` | pipeline | pipeline.chapter | main_exit_codes, retry_lazy_clear |
| `PipelineError` (except ref) | pipeline | lib.errors | translate main, commands/glossary |
| `chat` | consensus | llm.consensus | overbind_autofix, patch_flow, regen_commands, verify, verify_cascade |
| `_ACTIVE_FANS` (read) | consensus | llm.consensus | translate main |
| `chat` | client | llm.core | consensus, log_routing, patch_flow, verify |
| `resolve_model` | client | llm.probe | consensus |
| `_openai_client` | client | llm.openai_backend | anthropic_backend, client_cache, fatal_provider_errors, meta_contract, retry_policy, token_cap_ceiling |
| `_anthropic_client` | client | llm.anthropic_backend | anthropic_backend, meta_contract |
| `_DEFAULT_RETRY` | client | llm.retry | anthropic_backend, client_cache, fatal_provider_errors, meta_contract, sdk_transport |
| `time` (openai ladder) | client | llm.openai_backend.time | client_cache, retry_policy, anthropic_backend (install_openai_capture cases) |
| `time` (anthropic ladder) | client | llm.anthropic_backend.time | anthropic_backend (install_anthropic cases, e.g. e8) |
| `openai` (SDK binding) | client | llm.openai_backend.openai | sdk_transport |
| `anthropic` (SDK binding) | client | llm.anthropic_backend.anthropic | sdk_transport |
| `_run_path` | logger | logs.logger | characters_flow, cleanup_flow, consensus, glossary_concurrent_edit, logs_cli, logger, log_report, log_dashboard, log_routing, overbind_autofix, patch_flow, pipeline_log_events, speech_gate, token_cap_ceiling, verify_cascade |
| `_resolve_flags` | logger | logs.logger | logger |
| `STYLES_DIR` | styles | story.styles | bom_tolerance |
| `subprocess` | fix | review.fix | fix_guard |
| `_kill_tree`, `_REAP_TIMEOUT`, `_FINALIZE_WARN_S`, `_FINALIZE_POLL_S`, `subprocess`, `os` | autobuild | ebook.autobuild | autobuild |
| `review_glossary`, `write_report` | review | review.glossary | command_defaults |
| `search` | glossary | glossary.store | command_defaults |
| `cmd_status` | translate | commands.status | main_exit_codes |
| `cmd_review`, `cmd_review_fix` | translate | commands.review | command_defaults |
| `_cmd_glossary_search` | translate | commands.glossary | command_defaults |
| `_confirm_template_refresh` | translate | commands.support | migrate |
| `TEMPLATES_SRC_DIR`, `SKILL_ROOT` | translate | commands.support | migrate, git |
| `_load_novel_info` | translate | commands.support | bom_tolerance |
| `_maybe_autobuild` | translate | commands.support | epub_build |
| `_build_parser` | translate | translate (unchanged) | cli_doc |
| `save`, `_first_index` | characters | characters (flat, unchanged) | characters_flow, characters |
| `save_manifest`, `read_chapter` | project | project (flat, unchanged) | cleanup_flow, glossary_count |
| `_run`, `subprocess` | vcs | vcs (flat, unchanged) | git |

`client._MODEL_CACHE` (read/cleared in anthropic_backend case f) -> `llm.core._MODEL_CACHE`.


---

## 5. Phase briefs (each embedded verbatim for the implementer)

Every phase: implement ONCE in the isolated checkout; the implementer never runs
gates; the orchestrator runs them live (§6). Each phase ends green and committed
before the next begins. Doc mirrors update inside the phase that moves the code.

### D1 — logs package + shared helpers + text.py

**Scope:** establish the package pattern with the lowest-risk domain.

**File ops:**
- Create `lib/logs/__init__.py` (facade), `lib/logs/logger.py` (move whole
  `lib/logger.py`), `lib/logs/report.py` (move whole `lib/logreport.py`).
- Create `lib/logs/shared.py`: `_esc`, `_usage_tokens`, and one tolerant
  `read_jsonl(path)` unifying `logdashboard._rows`, `logreport._read_jsonl`,
  `translate._log_jsonl`. Verify the three tolerate BOM/blank/malformed lines
  identically (test_bom_tolerance pins this); if any differs, keep that reader
  domain-local and unify only the identical ones.
- Create `lib/logs/dashboard/__init__.py` (write facade: `_write_page`,
  `_write_json`, `write_dashboard`, `refresh`), `collect.py` and `render.py`
  per §3.4. `collect.py`/`render.py` import `_esc`/`_usage_tokens`/`read_jsonl`
  from `logs.shared` through the module object.
- Create `lib/text.py`: `_oneline` ONLY if `client._oneline` (179) and
  `characters._oneline` (50) are verified semantically identical (same limit
  behavior). If identical, both callers import `text._oneline`; if not, leave
  each in place and `text.py` is created later only when a verified pair exists.
- Case-by-case, default KEEP SEPARATE unless verified identical:
  `_strip_fence` (dashboard) vs `_strip_fences` (client); `contextual`
  (glossary vs characters). Record the verdict in the ledger.
- Delete `lib/logdashboard.py`, `lib/logreport.py`, `lib/logger.py`.

**Import rewrites:** every caller of logger/logreport/logdashboard (translate.py,
pipeline.py, consensus.py, verify.py, story.py, tn_recheck.py, review*.py, tests)
imports the new `logs.*` submodule objects. `logs.logger._run_path` stays a
module global.

**Seam migrations (§4):** `logger._run_path`/`_resolve_flags` -> `logs.logger`;
test_log_dashboard's swaps -> `dashboard.collect`/`dashboard.render`/`logs.shared`
per §3.4 (the suite carries ~55 swap sites; migrate each to the defining module).

**Doc mirrors:** update module-path mentions in file-formats.md, SKILL.md,
README.md, references/maintenance.md (logs surfaces).

**Acceptance:** gate green ×2; test_log_dashboard, test_logger, test_log_report,
test_log_routing, test_logs_cli green; dashboard HTML byte-shape unchanged.

**Steps:**
- [ ] Create logs package; move logger.py; rewrite its callers; migrate logger seams in tests.
- [ ] Move logreport.py -> logs/report.py; create logs/shared.py; dedup _esc/_usage_tokens/read_jsonl; rewrite report + dashboard callers.
- [ ] Split logdashboard.py into dashboard/collect.py + render.py + write facade; migrate test_log_dashboard seams.
- [ ] Verify _oneline pair; create lib/text.py only if identical; wire callers.
- [ ] Record case-by-case verdicts (_strip_fence, contextual) in the ledger.
- [ ] Delete the three old files; doc-mirror sweep.
- [ ] Orchestrator: gate ×2 + isolation verify; commit checkout.

**Commit:** `D1: logs package, shared JSONL/esc helpers, dashboard collect/render split`

### D2 — llm package

**Scope:** split client.py into backends/retry/core/probe/extract/errors; move
consensus.py. Provider resolution is touched -> copy `config.local.json` into the
checkout at bootstrap (workflow P2).

**File ops:** create `lib/llm/` per §3.3 (errors, retry, core, openai_backend,
anthropic_backend, probe, extract, consensus, __init__ facade). `core.chat`
looks up `retry._DEFAULT_RETRY` and dispatches to `openai_backend._chat_openai` /
`anthropic_backend._chat_anthropic` via those module objects. Each backend keeps
its OWN `import time` and `import openai`/`import anthropic` binding.
`_oneline` uses `lib/text.py` if D1 created it. Delete `lib/client.py`,
`lib/consensus.py`.

**Import rewrites:** pipeline._chat -> `llm.consensus`; translate main exception
wiring -> `llm.errors` + `lib.errors`; verify/story/tn_recheck/review/review_notes
and every client/consensus caller import the new `llm.*` submodule objects.
Internal calls use module objects, never name-imports: `core.chat` dispatches
through the `openai_backend`/`anthropic_backend` objects, and `consensus.chat`
calls `core.chat` through the `core` object.

**Seam migrations (§4):** all `client.*` and `consensus.*` rows. Per-suite
`time`: client_cache/retry_policy -> `llm.openai_backend.time`;
anthropic_backend install_anthropic cases (e.g. e8) -> `llm.anthropic_backend.time`,
install_openai_capture cases -> `llm.openai_backend.time`. `_MODEL_CACHE` ->
`llm.core._MODEL_CACHE`.

**Doc mirrors:** file-formats.md provider/client paths; SKILL.md/README.md
endpoint mentions; config.local.EXAMPLES.md if it names client internals.

**Acceptance:** gate green ×2; test_anthropic_backend, test_sdk_transport,
test_client_cache, test_retry_policy, test_fatal_provider_errors, test_ping,
test_consensus, test_meta_contract, test_token_cap_ceiling, test_log_routing green.

**Steps:**
- [ ] Create llm/errors.py + retry.py; move error classes and retry ladder.
- [ ] Create core.py (chat dispatch, cap/auth/url helpers); wire retry + backends via module objects.
- [ ] Create openai_backend.py + anthropic_backend.py (each with own time/SDK binding); move _chat_* and client builders.
- [ ] Create probe.py + extract.py; move resolve_model/probe and JSON extraction.
- [ ] Move consensus.py -> llm/consensus.py; create facade; rewrite all callers.
- [ ] Migrate client/consensus seams in tests (per-backend time); delete old files; doc sweep.
- [ ] Orchestrator: gate ×2 + isolation verify; commit checkout.

**Commit:** `D2: llm package — backends, retry, core, probe, extract, consensus`

### D3 — domain moves (glossary, review, notes, story, ebook)

**Scope:** whole-file moves per §3.6 + facades; targeted dedup; characters.py
stays flat.

**File ops:** create the five packages and move files per §3.6. `characters.py`
NOT moved (frozen v021). Update `calibrate_speech.py` import:
`from lib import findings, project` -> `from lib.review import findings` +
`from lib import project`. Case-by-case dedup, default KEEP SEPARATE unless
verified identical: `_finding` (findings.py:113 vs review.py:58) ->
`review.findings` if identical; `_model_findings` (review vs review_notes) and
`write_report` scaffolding -> only if identical. Record verdicts in the ledger.

**Import rewrites:** every caller (pipeline, translate, tests, calibrate_speech)
imports the new submodule objects (`glossary.store`, `glossary.balance`,
`glossary.verify`, `review.glossary`, `review.notes`, `review.fix`,
`review.findings`, `notes.tn`, `notes.recheck`, `story.recap`, `story.profile`,
`story.styles`, `ebook.*`).

**Seam migrations (§4):** `review.review_glossary`/`write_report` ->
`review.glossary`; `glossary.search` -> `glossary.store`; `fix.subprocess` ->
`review.fix`; `styles.STYLES_DIR` -> `story.styles`; `autobuild.*` ->
`ebook.autobuild`; characters/project/vcs unchanged.

**Doc mirrors:** references/maintenance.md (review/fix/glossary command paths),
file-formats.md (module paths), ingestion.md, SKILL.md/README.md.

**Acceptance:** gate green ×2; **calibrate_speech.py --help exits 0** (import
smoke — not gate-covered); test_glossary_*, test_review_*, test_fix_guard,
test_characters*, test_epub_*, test_cover, test_autobuild, test_bom_tolerance,
test_styles_assets, test_catalogues green.

**Steps:**
- [ ] Create glossary/ (store, balance, verify) + facade; rewrite callers; migrate glossary.search seam.
- [ ] Create review/ (glossary, notes, fix, findings) + facade; rewrite callers; migrate review/fix seams; verify _finding/_model_findings pairs.
- [ ] Create notes/ (tn, recheck), story/ (recap, profile, styles), ebook/ (epub, cover, assemble, autobuild) + facades; rewrite callers; migrate styles/autobuild seams.
- [ ] Update calibrate_speech.py import; run its --help smoke check in the checkout.
- [ ] Delete old files; doc-mirror sweep.
- [ ] Orchestrator: gate ×2 + calibrate smoke + isolation verify; commit checkout.

**Commit:** `D3: glossary/review/notes/story/ebook packages; characters stays flat for v021`

### D4 — pipeline leaves

**Scope:** extract the leaf domains from pipeline.py; `_run_chapter` stays WHOLE.

**File ops:** create `lib/pipeline/` with chat.py, util.py, state.py,
templates.py, chunking.py, patching.py, schemas.py, events.py, chapter.py,
__init__ facade (§3.2). chapter.py holds `run_chapter`, `_run_chapter` (whole),
`run_range`, `_chapter_subject`, `STAGES`, `_STAGE_IDX`, the growth functions
and `_check_refusal_rate` (these move to growth.py/stages.py in D5). Leaf modules
are imported by chapter.py through module objects. Delete `lib/pipeline.py`.

**Import rewrites:** translate.py and commands-to-be import `pipeline.chapter`
for run_chapter/run_range and `pipeline.util` for parse_range; the facade
re-exports the public names. Every pipeline caller in tests imports the new
submodule objects. chapter.py calls its leaves through module objects
(`chat._chat`, `state.save_state`, `patching._select_patch_targets`, `chunking.*`);
`run_range` calls `run_chapter` locally. No name-imports of swapped helpers.

**Seam migrations (§4):** `pipeline._chat` -> `pipeline.chat`;
`save_state` -> `pipeline.state`; `_select_patch_targets` -> `pipeline.patching`;
`_TOKEN_CAP_WARNED` -> `pipeline.chunking`; `run_chapter` -> `pipeline.chapter`.
test_patch_flow (~280 swap sites) and test_patch_targets migrate each swap to the
defining module per §3.2.

**Doc mirrors:** file-formats.md pipeline paths; SKILL.md/README.md stage
descriptions if they name module files.

**Acceptance:** gate green ×2; test_patch_flow, test_patch_targets, test_chunking,
test_token_cap_ceiling, test_neighbor_context, test_cleanup_flow,
test_glossary_count green; `gen_cli_doc.py --check` no diff.

**Steps:**
- [ ] Create pipeline/chat.py + util.py + state.py + schemas.py; move the mapped functions/constants.
- [ ] Create templates.py + chunking.py + patching.py + events.py; move mapped functions.
- [ ] Create chapter.py; move run_chapter/_run_chapter (whole)/run_range/_chapter_subject + growth + _check_refusal_rate; wire leaf modules via module objects.
- [ ] Create facade; rewrite all callers; migrate pipeline seams in tests.
- [ ] Delete pipeline.py; doc sweep.
- [ ] Orchestrator: gate ×2 + cli --check + isolation verify; commit checkout.

**Commit:** `D4: pipeline package leaves — chat/util/state/templates/chunking/patching/schemas/events`

### D5 — pipeline core (behavior-risk peak; deepest audit)

**Scope:** extract growth.py; decompose `_run_chapter` into context.py +
stages.py + a slim chapter.py loop. ZERO behavior change is the bar.

**ChapterRun (context.py) — concrete design:**
- Constructor args: `project_dir, file, cfg, force, paths, manifest, entry, tag,
  verify_on_faith`.
- `prepare()` computes the setup attributes (verbatim from _run_chapter
  2032–2170): `stem`, `state` (load + normalize: stage validation, pipeline
  version migration, PATCH rescue, resume reset), `stages_run=[]`,
  `attempts_run=0`, `source_lines`, `fm`, `body_for_counts`, `chapter_order`,
  `templates_dir`, `tpl_translation`, `tpl_glossary_expand`,
  `tpl_glossary_merge`, `tpl_glossary_cleanup`, `tpl_faithfulness`,
  `faith_anchored`, `tpl_tn_generate`, `max_attempts`, `g`,
  `characters_enabled`, `char_data`, `char_reason`, `novel_info`,
  `style_summary`, `style_profile`, `novel_background`, `prev_recap`,
  `recap_section`, `neighbor_section`. The empty-source guard sets
  `terminal=("needs-review", state, stages_run, attempts_run)`.
- Per-attempt attributes reset at the loop head: `glossary_str`, `char_pairs`,
  `char_section`, `failed_stage=None`, `patch_escalated=False`, `start_idx`,
  `lines`, `faith_errored`, `balance_signals`, `count_attempt`.
- Methods = the verbatim closure bodies: `advance`, `patch_round`,
  `stage_enter`, `stage_exit`, `log_gate`, `log_escalation`, `log_result`,
  `log_chunk`, `log_feedback`, `balance_signals_section`, `build_ctx`.
- `terminal: tuple | None` — set by a stage that ends the chapter early.

**stages.py — one function per stage:** `translate(run)`, `validate(run)`,
`balance(run)`, `faith(run)`, `patch(run)`, `glossary_expand(run)`,
`character_update(run)`, `tn_generate(run)`, `tn_dedup(run)`, `assemble(run)`.
Each is the verbatim block body (source 2306–3008) with shared locals replaced by
`run.` attributes; on failure it sets `run.failed_stage`; `assemble` sets
`run.terminal=("translated", ...)`; the whipsaw/overbind needs-review stop sets
`run.terminal=("needs-review", ...)`. `_check_refusal_rate` moves here.

**chapter.py loop (slim):** `prepare()`; `while True:` reset per-attempt
attributes; recompute glossary/char contextual sections; for each stage in order
guard `if run.failed_stage is None and run.start_idx <= _STAGE_IDX[X]:` call it;
after each, `if run.terminal: return run.terminal`; `if run.failed_stage: break`.
Then the VERBATIM failure tail (escalation logging, patch reset, attempt++,
stage=TRANSLATE, chunks clear, rejected save, feedback log, attempt_failed event,
glossary fix-retry grant, max-attempts needs-review). `run_chapter` lifecycle
wrapper and `run_range` unchanged.

**growth.py:** the 15 growth functions (§3.2) move out of chapter.py.

**Module-object calls:** stages call `chat._chat` via the `chat` object; growth
calls `chat`/`state` via their objects; ChapterRun methods call `logger.log_event`
via the `logs.logger` object. No name-imports of swapped helpers.

**Docstring fix:** `_run_chapter`'s stale docstring says it returns
`(outcome, state, stages_run)`; it returns the 4-tuple
`(outcome, state, stages_run, attempts_run)`. Correct it during decomposition.

**Seam migrations:** any test swapping a growth helper targets `pipeline.growth`;
stage-level swaps target `pipeline.stages`; `_chat` stays `pipeline.chat`.

**Acceptance:** gate green ×2 PLUS event-order/budget evidence:
test_pipeline_log_events, test_patch_flow, test_retry_feedback,
test_overbind_autofix, test_cleanup_flow, test_characters_flow, test_chunking,
test_token_cap_ceiling, test_neighbor_context, test_retry_policy,
test_fatal_provider_errors, test_status_degrade, test_speech_gate,
test_glossary_concurrent_edit green. Deepest audit: event-order, budget, and
seam-integrity lenses against the pinned goal.

**Steps:**
- [ ] Extract growth.py; rewrite chapter.py callers; migrate growth seams.
- [ ] Create context.py ChapterRun (fields + methods above); move setup + closures verbatim.
- [ ] Create stages.py; extract each stage block verbatim into its function; wire run attributes.
- [ ] Slim chapter.py to prepare + loop + failure tail; fix the stale docstring.
- [ ] Migrate remaining seams; orchestrator: gate ×2 + event-order evidence + isolation verify; commit.

**Commit:** `D5: decompose _run_chapter into ChapterRun + per-stage functions; extract growth`

### D6 — commands package + thin entry

**Scope:** move command implementations out of translate.py; rewire the parser.

**File ops:** create `lib/commands/` per §3.5 (support, init, run, glossary,
review, verify, notes, voice, status, logs, build, maintenance, __init__ facade).
translate.py keeps bootstrap, CliError/_fail, _build_parser, resolve_project_dir,
main, SCRIPT_DIR. The 27 `set_defaults(func=...)` sites wire through owning
submodule objects. main() exception wiring per §3.5. `commands/logs.py` uses
`logs.shared.read_jsonl`.

**Seam migrations (§4):** `translate.cmd_status` -> `commands.status`;
`cmd_review`/`cmd_review_fix` -> `commands.review`; `_cmd_glossary_search` ->
`commands.glossary`; `_confirm_template_refresh`/`TEMPLATES_SRC_DIR`/`SKILL_ROOT`/
`_load_novel_info`/`_maybe_autobuild` -> `commands.support`; `_build_parser`
stays on translate. Because main() builds the parser at call time, a swap on the
owning module before main() takes effect.

**Doc mirrors:** SKILL.md/README.md module mentions; file-formats.md paths;
maintenance.md. cli.md must NOT change.

**Acceptance:** gate green ×2; `gen_cli_doc.py --check` no diff (byte-identity);
test_cli_doc, test_command_defaults, test_main_exit_codes, test_parser_project,
test_migrate, test_git, test_epub_build, test_bom_tolerance green. Final
full-gate re-runs and doc-sweep re-read close the campaign.

**Steps:**
- [ ] Create commands/support.py (constants + shared helpers); migrate support seams.
- [ ] Create the command family modules; move cmd_* functions; decompose cmd_init into steps.
- [ ] Rewire _build_parser via submodule objects; update main() exception wiring; slim translate.py.
- [ ] Migrate cmd seams in tests; doc-mirror sweep.
- [ ] Orchestrator: gate ×2 + cli --check + isolation verify; commit.

**Commit:** `D6: commands package; translate.py reduced to parser + main + bootstrap`

---

## 6. Verification protocol (per workflows/verification-loop.md)

**P1 — one static audit round** on this plan before implementation: parallel lens
fan-out, goal-testability first, then feasibility, conventions, seam-integrity.
Open the ledger `AUDIT-2026-12-10-domain-refactor.md`.

**P2 — bootstrap:**
```sh
git worktree add D:/Repos/vibed/translate-skill-wt-domain-refactor -b scratch/domain-refactor
```
Commit PLAN/AUDIT/spec on the scratch branch (they do not travel otherwise).
Copy `novel-translator/config.local.json` into the checkout for D2+ (provider
resolution). Record the baseline:
`python workflows/check_isolation.py --record --repo D:/Repos/vibed/translate-skill`.

**Gate (orchestrator runs live, never the implementer):**
`uv run <checkout-abs>/tests/run_all.py` (~65s, 50 suites). Run >=2× per phase;
a single green is not evidence (clock-race rule). Vacuous-green probe once per
checkout shape: a real suite passes from an unrelated cwd; a nonexistent suite
exits 2. Fix loop cap 5 per round; not green after cap = round fails loudly,
audit skipped.

**Isolation:** `python workflows/check_isolation.py --verify --repo D:/Repos/vibed/translate-skill`
before AND after every phase; exit 1 = contamination, round invalid.

**Roles (model passed explicitly at every task dispatch):**
- Implementer / fixer / test-author: `minimax/MiniMax-M3.1-Flash-Preview`.
- Auditor / confirmer: `minimax/MiniMax-M3`.

**Lenses per round:** goal-conformance, conventions, correctness-and-security,
PLUS seam-integrity (every swapped name resolves to its §4 lookup module; every
production caller under test imports that same object; no vacuous swap) and
CLI-byte-identity (`gen_cli_doc.py --check`). D5 adds an event-order/budget lens.
Auditors test against the §0 pinned goal and AGENTS.md, never the plan's internal
consistency.

**Ledger:** findings, dispositions, and live evidence (command, exit code, output
excerpt) per round. A plan claim invalidated by evidence gets the plan amended
and recorded as a verified deviation. Commit the checkout after each green round.

**Dn:** whole-branch diff audit against the base + manual walkthrough.

---

## 7. Landing (P4)

- cli.md needs no regeneration (parser identical); no artifact regen required.
- `git merge --ff-only scratch/domain-refactor`
- `git worktree remove D:/Repos/vibed/translate-skill-wt-domain-refactor`
- `git branch -d scratch/domain-refactor`
- Final on main: gate ×2; doc-sweep re-read; grep sweep for retired module files
  (§0.5); confirm no prose comments; confirm the §3 domain map exists.

---

## 8. Decisions & verified deviations (spec amended in this commit)

| # | Decision | Evidence |
|---|---|---|
| 1 | `characters.py` stays flat, NOT in story/ | frozen v021.py:58 imports `lib.characters`; moving it breaks a migration that must not be edited |
| 2 | backend modules named `openai_backend.py`/`anthropic_backend.py` | avoids `llm.openai.openai` SDK/module shadowing; clearer swap targets |
| 3 | pipeline adds `chat.py`, `util.py`, `context.py`, `stages.py`; range helpers folded into util.py | `_chat` is the universal test injection seam and deserves its own module; ChapterRun is substantial |
| 4 | `calibrate_speech.py` import line follows findings; smoke-checked explicitly | no run_all suite imports it (grep confirmed); a broken import would hide behind green |
| 5 | production call sites use defining submodule objects; facades re-export only | keeps every attribute swap live regardless of moves (seam rule §2) |
| 6 | `_run_chapter` stale docstring (3-tuple vs actual 4-tuple) fixed in D5 | source 2032 docstring vs returns at 2160/3008 |
| 7 | `lib/text.py` only for verified-identical helpers; case-by-case pairs default separate | behavior-over-DRY rule |
| 8 | mock_server.py / review-e2e are manual-only and unaffected: mock_server.py imports only stdlib (base64/json/re/sys/http.server, no lib dependency); review-e2e is README+config.json+glossary.json driving the unchanged CLI | verified by grep of tests/mock_server.py imports and tests/review-e2e/ contents |

