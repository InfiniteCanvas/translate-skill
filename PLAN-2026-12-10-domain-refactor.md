# PLAN: Domain-Package Refactor of the Translation Skill

- **Date:** 2026-12-10 (amended after the P1 static audit; see ledger)
- **Ledger:** `AUDIT-2026-12-10-domain-refactor.md`
- **Spec:** `docs/superpowers/specs/2026-12-10-domain-refactor-design.md` (approved; amended for the deviations in §8)
- **Migration required:** **No.** Reorganizes `scripts/` internals only. Project data shapes, CLI surface, exit codes, `assets/templates/` unchanged. `scripts/migrations/` frozen.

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

1. `uv run <checkout>/tests/run_all.py` introduces NO NEW failures vs the base
   run, on at least two consecutive runs per phase; every suite reports a
   non-zero check count. Known baseline environmental exclusions (confirmed
   failing on base 7fd652e — Windows temp short-path: tests expect R:\Temp but
   argparse/subprocess see C:\PROGRA~3\Temp): test_fix_guard.py checks 10e/10f;
   test_parser_project.py (~20 path-resolution checks). These are not refactor
   regressions and are out of scope (Non-Goal: unrelated fixes).
2. `uv run <checkout>/novel-translator/scripts/gen_cli_doc.py --check` reports
   no diff (cli.md byte-identical). This also serves as the hermetic import
   smoke for translate.py (it imports translate under uv).
3. `python workflows/check_isolation.py --verify --repo D:/Repos/vibed/translate-skill`
   exits 0 at every phase boundary.
4. `uv run <checkout>/novel-translator/scripts/calibrate_speech.py --help` exits
   0 (import smoke; this tool imports `lib.findings` and is NOT exercised by any
   run_all suite, so it is smoke-checked in the phase that moves findings, D3).
5. No production or test import resolves to a deleted module file. Decidable
   evidence: the green gate (1) plus the hermetic import smokes (2, 4). The grep
   sweep for retired paths (§3.6) is a secondary aid only. **Stale-swap detection
   is NOT decided here** — a present-but-wrong-object swap stays vacuously green
   under the gate (direct attribute assignment silently creates attributes); it
   is decided by clause 6's seam audit.
6. Every swapped name in §4 resolves to its pinned lookup module, AND every
   production caller exercised by a swapping suite imports that same object.
   Decision procedure (seam-integrity lens): for each §4 name, grep the
   production callers the swapping suite drives, confirm each resolves the name
   on the pinned defining submodule object (not a facade re-export, not an
   import-time name-binding), and confirm the suite swaps that same object.
   "Under test" = the production call path the suite's assertions exercise.
7. The final domain map (§3) exists on main after ff merge. Comment cleanliness
   is scoped to refactor-touched code: every module a phase moves or creates is
   docstrings-only (permitted constructs: shebang, PEP 723 block,
   `# type: ignore`, `# noqa` — see §8 deviation). Each phase strips prose
   `#` comments from the modules it moves, relocating load-bearing rationale to
   docstrings or doc mirrors. Pre-existing prose-comment debt in untouched flat
   files (e.g. config.py:60-80, replace.py:150-153) is recorded as baseline, not
   introduced by this refactor. Import-only rewrites of flat remainders (replace.py,
   characters.py in D3) do NOT trigger comment cleanup; cleanup applies to modules
   a phase MOVES or CREATES.

---

## 1. Goals & Non-Goals

**Goals:** the domain map; decomposition of the four monoliths; consolidation of
verified-identical helpers; tests migrated in lockstep; doc mirrors current per
phase; comment cleanup of moved modules.

**Non-Goals:** CLI surface changes; project data-shape changes; new migrations;
editing shipped templates/assets; touching migration code; root-level repo
tidying; performance work; provider-routing changes; rewriting
calibrate_speech/gen_cli_doc internals beyond import lines; repo-wide comment
audit of untouched files.

---

## 2. Global constraints (every task inherits these)

- **Comments:** moved/created modules carry no prose `#` comments; docstrings
  only. Permitted: shebang, PEP 723 `# /// script`, `# type: ignore[...]`,
  `# noqa` (functional tool-parsed constructs; §8 records the `# noqa`
  deviation from AGENTS.md's literal list). Integration suites may keep a
  suite-level docstring; never comment an individual test or a unit-test file.
- **Seam rule (the hinge):** EVERY cross-module access goes through the DEFINING
  submodule object (`from lib.X import Y` then `Y.name(...)`). This applies to
  swapped AND non-swapped names alike — no production caller or test resolves a
  moved name through a package facade or an import-time name-binding. Tests swap
  the same defining-submodule object the caller imports. §4 pins the lookup
  module for every swapped name. A caller left on a facade re-export while its
  test swaps the submodule is a silently vacuous test (the seam-integrity lens
  catches it). Non-swapped names may be name-imported FROM the defining submodule
  (`from lib.X.Y import name`) since no swap intercepts them, but module-object
  access is preferred for uniformity.
- **Facade rule:** each package `__init__.py` re-exports the domain's public
  names for import convenience and API documentation ONLY. Facades are NEVER
  production call sites and NOT shims for old paths. Old module files are
  deleted, not kept as re-export stubs. Because production never calls through a
  facade, a facade re-export cannot create a vacuous-swap trap.
- **Frozen:** `scripts/migrations/**` (v001–v021, common.py, __init__.py),
  `assets/templates/**`, `assets/styles/**`, `assets/catalogues/**`.
  `lib/characters.py` stays flat (frozen v021 imports `lib.characters`).
- **Flat remainders:** config.py, project.py, errors.py, characters.py,
  replace.py, vcs.py keep their paths.
- **`__file__` anchors:** any moved module computing a path from
  `Path(__file__).resolve().parent...` MUST re-base the parent count to its new
  depth (or compute from a stable skill-root anchor). Known anchors (ALL must re-base):
  `pipeline._SKILL_TEMPLATES` (pipeline.py:611, parent×3 -> templates.py depth),
  `logdashboard.DASHBOARD_DIR` (logdashboard.py:61, parent×3 -> dashboard depth),
  `autobuild._SCRIPT_PATH` (autobuild.py:30, parent×2 -> ebook/autobuild.py parent×3;
  **gate-INVISIBLE** — test_autobuild does not exercise the spawn, so verify the
  resolved path points at scripts/translate.py manually), and
  `styles.STYLES_DIR` (styles.py:7, parent×3 -> story/styles.py parent×4;
  gate-visible via test_styles_assets). Tests asserting these re-base in lockstep.
- **Doc mirrors:** each phase updates the mirrors naming the modules it moves:
  references/file-formats.md, SKILL.md, README.md, references/maintenance.md,
  references/ingestion.md, **AGENTS.md** (clock-race paragraph names
  logger._start_run/logdashboard.collect), and **config.local.EXAMPLES.md**
  (names client.chat/consensus.chat/lib/client.py). cli.md must NOT change.
- **Gate discipline:** implementer NEVER runs gates; orchestrator runs them live
  and branches on exit codes. Fix cap 5 per round. Never weaken/skip a test.
- **Behavior over DRY:** consolidate only helpers verified semantically
  identical; any difference keeps them domain-local.

---

## 3. Target file map and function mappings

### 3.1 Tree

```
scripts/
  translate.py            # entry: bootstrap, _build_parser, resolve_project_dir, main()
  gen_cli_doc.py          # unchanged (imports translate)
  calibrate_speech.py     # import line: from lib.review import findings
  lib/
    config.py project.py errors.py characters.py replace.py vcs.py   # flat
    text.py               # OPTIONAL: only if a verified-identical helper pair exists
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

### 3.2 pipeline.py -> pipeline/ (EXHAUSTIVE: every function, constant, schema, global)

| Target | Names (source line) |
|---|---|
| chat.py | `_chat` (1644) |
| util.py | `_cfg_value` (445), `_is_count` (1600), `parse_range` (370), `_entry_number` (335), `_entry_keys` (339), `_name_matches` (362), `_RANGE_RE` (281), `_KEY_RE` (280) |
| state.py | `STATE_VERSION` (79), `_state_path` (415), `load_state` (419), `save_state` (436) |
| templates.py | `_lang_name` (297), `LANG_NAMES` (283), `fill` (304), `_shipped_revisions` (616), `_is_shipped_leftover` (637), `_load_template` (651), `_SKILL_TEMPLATES` (611, **re-base __file__**), `HISTORY_FILE` (613), `_gate_corpus` (674), `_GATE_CORPUS` (671), `background_section` (539), `_neighbor_body` (554), `build_neighbor_section` (565), `_feedback_section` (504) |
| chunking.py | `_TOKEN_CAP_WARNED` (1150), `MIN_TRANSLATOR_MAX_TOKENS` (1152), `_line_output_cost` (1136), `_escalated_cap` (1155), `_note_token_cap` (1178), `_check_translator_caps` (1196), `_pack_chunks` (1241), `_response_cut` (1297), `_cited_lines` (1322), `_translator_pack_cap` (1344), `_patch_output_estimate` (1352), `_patch_max_tokens` (1360), `_patching_disabled` (1367) |
| patching.py | `_norm_label` (1375), `_select_patch_targets` (1380), `_build_patch_windows` (1473), `_render_patch_windows` (1507), `_issue_text` (1531), `_issues_feedback` (1537), `_render_patch_issues` (1546), `_check_patch_response` (1557), `_valid_patch_job` (1605), `_patch_speech_section` (1625), `PATCH_ESCALATION_REASONS` (1317), `_PATCH_SEVERITIES` (1306), `_LINE_CITE_RE` (1308), `_CITE_PART_RE` (1312), `_SPEECH_BULLET_RE` (1315), `ISSUE_SEVERITIES` (148), `ISSUE_CATEGORIES` (150) |
| growth.py | `_apply_glossary_proposal` (685), `pending_context_terms` (838), `glossary_context_context` (850), `_pending_terms_block` (881), `apply_contexts` (906), `expand_glossary_terms` (937), `glossary_expand_context` (1002), `_cleanup_drift_signals` (1036), `_apply_pending_cleanup` (1114), `_investigate_glossary_rejection` (1722), `_glossary_terms_snapshot` (1788), `_save_glossary_changes` (1797), `_record_term_declines` (1837), `_contested_term` (1864), `_handle_overbind` (1897) |
| schemas.py | `TRANSLATION_SCHEMA` (81), `TERMS_SCHEMA` (97), `CHARACTER_UPDATE_SCHEMA` (121), `VERDICT_SCHEMA` (153), `LEGACY_VERDICT_SCHEMA` (177), `PATCH_SCHEMA` (187), `NOTES_SCHEMA` (204), `MERGE_SCHEMA` (227), `CONTEXTS_SCHEMA` (240), `CLEANUP_SCHEMA` (260) |
| events.py | `_log_chapter_start` (1708), `_log_chapter_end` (1963), `_notes_report_line` (1667) |
| chapter.py | `run_chapter` (1995), `_run_chapter` (2032), `run_range` (3016), `_chapter_subject` (3008), `STAGES` (66), `_STAGE_IDX` (279), `_REFUSAL_FLOOR` (468), `_check_refusal_rate` (471) |
| context.py (D5) | `ChapterRun` — closures become methods; carries all cross-stage locals (§5 D5) |
| stages.py (D5) | per-stage body functions (§5 D5) |
| __init__.py | facade re-export (convenience only, never a call site): run_chapter, run_range, parse_range, STAGES, STATE_VERSION, fill, _lang_name, and the schemas/constants external callers use; `PipelineError` alias (pipeline.py:301, = lib.errors.PipelineError) re-exported here |

D4 moves everything except context.py/stages.py (created in D5); until D5,
chapter.py holds `_run_chapter` whole plus the growth functions and
`_check_refusal_rate`. **Every `pipeline.X` access in scripts/ and tests/ is
rewritten to `pipeline.<submodule>.X` per this table** — the complete distinct
name set accessed externally includes: load_state, save_state, parse_range,
run_range, run_chapter, _load_template, _chat, fill, _lang_name, _cfg_value,
_is_count, background_section, build_neighbor_section, _feedback_section,
glossary_expand_context, expand_glossary_terms, pending_context_terms,
glossary_context_context, apply_contexts, _apply_glossary_proposal,
_glossary_terms_snapshot, _save_glossary_changes, _gate_corpus, _GATE_CORPUS,
_pack_chunks, _line_output_cost, _escalated_cap, _check_translator_caps,
_TOKEN_CAP_WARNED, _patch_max_tokens, _cited_lines, _select_patch_targets,
_build_patch_windows, _render_patch_windows, _render_patch_issues,
_check_patch_response, _valid_patch_job, _contested_term, _record_term_declines,
_shipped_revisions, _notes_report_line, PipelineError, STAGES, STATE_VERSION,
TRANSLATION_SCHEMA, TERMS_SCHEMA, VERDICT_SCHEMA, LEGACY_VERDICT_SCHEMA,
PATCH_SCHEMA, NOTES_SCHEMA, CONTEXTS_SCHEMA, MERGE_SCHEMA, CLEANUP_SCHEMA,
CHARACTER_UPDATE_SCHEMA, ISSUE_SEVERITIES, ISSUE_CATEGORIES, LANG_NAMES,
HISTORY_FILE, _SKILL_TEMPLATES, MIN_TRANSLATOR_MAX_TOKENS, PATCH_ESCALATION_REASONS,
_KEY_RE. Production callers of the swapped `_chat` include story.py:173 and
tn_recheck.py:66 (rewrite to `pipeline.chat._chat`); consensus.py:111/358 use
`_load_template`/`fill` (rewrite to `pipeline.templates`).

### 3.3 client.py -> llm/ (EXHAUSTIVE)

| Target | Names (source line) |
|---|---|
| errors.py | `LLMError` (40), `LLMFatal` (44), `LLMExhausted` (66), `_PipelineError` alias (20, = lib.errors.PipelineError; preserves `pipeline.PipelineError is client._PipelineError` identity asserted by test_fatal_provider_errors:303) |
| retry.py | `_DEFAULT_RETRY` (28), `ZAI_FATAL_CODES`, `_fatal_code` (125), `_status_fatal_code` (152), `_error_text` (168), `_header_text` (187), `_retry_after_seconds` (200), `_wait_seconds` (261) |
| core.py | `_OPENAI_PROTOCOL`, `_ANTHROPIC_PROTOCOL`, `chat` (583), `_resolve_cap` (542), `_v1_url` (286), `_resolved_api_key` (300), `auth_headers` (310), `_bearer_key` (319), `_oneline` (179, **stays domain-local — NOT identical to characters._oneline**) |
| openai_backend.py | `import openai`, `import time`, `_openai_client` (325), `_openai_auth_extra` (353), `_usage_dict` (367), `_chat_openai` (659) |
| anthropic_backend.py | `import anthropic`, `import time`, `_anthropic_client` (340), `_anthropic_auth_extra` (360), `_anthropic_meta_usage` (381), `_normalize_anthropic_usage` (386), `_chat_anthropic` (918) |
| probe.py | `resolve_model` (399), `probe` (450), `_MODEL_CACHE` (93, **moves here beside its only reader/writer resolve_model**) |
| extract.py | `_strip_fences` (1140), `_matching_span` (1149), `extract_json` (1178) |
| consensus.py | whole lib/consensus.py: `_resolve_template`, `_model_label`, `_trace_hook`, `_log_fatal`, `chat`, `_ACTIVE_FANS` |
| __init__.py | facade re-export (convenience only): chat, resolve_model, extract_json, auth_headers, LLMError, LLMFatal, LLMExhausted — **probe() deliberately NOT re-exported** (D2 verified deviation §8.25: a function re-export shadows the llm.probe submodule attribute and breaks defining-submodule imports) |

`core.chat` looks up `retry._DEFAULT_RETRY` and dispatches to
`openai_backend._chat_openai` / `anthropic_backend._chat_anthropic` through those
module objects. Constants unassigned in the original table (D2, §8.26):
`_CHAT_TIMEOUT`/`_THINK_BLOCK_RE`/`_GUIDED_UNSUPPORTED_RE` live in core.py;
`_MODELS_TIMEOUT` in probe.py; `_PAIRS`/`_FENCE_RE` in extract.py — single
definitions, read through module objects at call time. Each backend sleeps via its OWN `time` binding (openai 793/849;
anthropic 1037/1084). `characters._oneline` stays in characters.py (flat).

### 3.4 logdashboard.py -> logs/ (EXHAUSTIVE)

| Target | Names (source line) |
|---|---|
| logs/shared.py | `_usage_tokens` (145, verified identical to logreport's), `read_jsonl` (**conditional** unification of `_rows` 77 / logreport.`_read_jsonl` 50 / translate.`_log_jsonl` 2459 — only if tolerance AND return type verified identical; see D1). **`_esc` is NOT shared** (F1). |
| dashboard/collect.py | `_esc` (99, **quote=True, domain-local**), `_num` (108), `_fmt_duration` (116), `_fmt_count` (129), `_sort_key` (137), `_tier1` (156), `_chapter_buckets` (169), `_index_runs` (184), `_stage_spans` (226), `_gates` (264), `_patches` (282), `_latest_run_file` (302), `_strip_fence` (339), `_parse_body` (359), `_json_array_of_i_t` (403), `_collect_calls` (457), `_calls` (578), `_degraded` (605), `_project_runs` (612), `_epub` (634), `_epub_blocks` (658), `_meta` (682), `collect` (709), constants `_NUM_RE` (65), `_EPUB_HEAD_RE` (67), `_PATH_RE` (70), `_OUTCOME_OK/WARN/BAD` (72-74), `_PATCH_EVENTS` (278), `_MERGE_KEYS` (400), `REPORT_NAME`/`REPORT_JSON_NAME`/`INDEX_NAME` (57-59), `DASHBOARD_DIR` (61, **re-base __file__ parent count to new depth**) |
| dashboard/render.py | `_asset` (905), `_stamp` (923), `_stage_colours` (938), `_STAGE_COLOURS` (919), `_figure` (943), `_masthead` (949), `_ledger` (979), `_chapter_tokens` (1066), `_tip_text` (1074), `_ledger_body` (1086), `_run_tokens` (1150), `_chips` (1158), `_token_table` (1177), `_model_table` (1197), `_patch_summary` (1216), `_health` (1239), `_runs_table` (1286), `_encode_blob` (1304), `key_task` (1325), `_ledger_blob` (1337), `_call_ledger` (1386), `_unpaired_events` (1488), `_section` (1513), `render` (1519) |
| dashboard/__init__.py | `_write_page` (1602), `_write_json` (1636), `write_dashboard` (1650), `refresh` (1680) |
| logs/logger.py | whole lib/logger.py (incl. `_run_path`, `_resolve_flags`) |
| logs/report.py | whole lib/logreport.py; keeps its OWN `_esc` (39, **quote=False**); `_usage_tokens`/`_read_jsonl` use shared only if verified identical |
| logs/__init__.py | facade re-export (convenience only): log_event, index_line, write_full_report, write_dashboard, refresh |

`_strip_fence` (dashboard) vs `_strip_fences` (extract): NOT merged unless
verified identical; default separate. test_log_dashboard:1465-1479 asserts
`logdashboard.__file__`-relative assets and reads source text (case 28c) — these
re-base to the new dashboard module location in lockstep.

### 3.5 translate.py -> commands/ + entry (EXHAUSTIVE)

Entry keeps: bootstrap (1–72), `_build_parser` (2142–2447),
`resolve_project_dir` (2447), `main` (2718). **`CliError` (73) and `_fail` (77)
move to commands/support.py** (breaks the commands↔translate cycle, F8).
`SCRIPT_DIR` stays in entry for the sys.path bootstrap; commands/support.py
derives its OWN `SKILL_ROOT`/`ASSETS_DIR`/`CATALOGUES_DIR`/`TEMPLATES_SRC_DIR`
independently from `Path(__file__).resolve()` (support.py is at
lib/commands/support.py → parents: commands→lib→scripts→skill-root), NOT from
translate.SCRIPT_DIR.

| Target | Names (source line) |
|---|---|
| commands/support.py | `CliError` (73), `_fail` (77), `SKILL_ROOT`, `ASSETS_DIR`, `CATALOGUES_DIR`, `TEMPLATES_SRC_DIR`, `MARK_STATUSES`, `_run_start` (81), `_run_end` (106), `_load_config` (129), `_load_manifest` (138), `_probe_glossary` (147), `_load_config_lenient` (156), `_load_config_for_migrate` (177), `_maybe_autobuild` (197), `_load_novel_info` (225), `_confirm_template_refresh` (787) |
| commands/init.py | `cmd_init` (279), `cmd_sync` (513), `_report_repairs` (559), `cmd_sync_config` (604), `cmd_seed` (738), `cmd_migrate` (805) |
| commands/run.py | `cmd_translate` (1016), `cmd_retry` (1055), `cmd_mark` (1108) |
| commands/glossary.py | `cmd_glossary` (1571), `cmd_glossary_expand` (1590), `cmd_glossary_context` (1660), `_flip_confirmed` (1740), `_chapters_with_term` (1761), `_run_cascade_verify` (1790), `_cmd_glossary_replace` (1874), `_cmd_glossary_set` (1912), `_cmd_glossary_merge` (1970), `_cmd_glossary_retire` (2004), `_cmd_glossary_search` (2022), `_cmd_glossary_count` (2073) |
| commands/review.py | `cmd_review_fix` (1296), `cmd_review_notes` (1419), `cmd_review` (1442) |
| commands/verify.py | `cmd_verify` (1203) |
| commands/notes.py | `cmd_tn` (1129), `cmd_recap` (1157) |
| commands/voice.py | `cmd_profile` (883), `cmd_styles` (923) |
| commands/status.py | `cmd_status` (935), `_report_completeness` (571), `_report_ignored_chapters` (261) |
| commands/logs.py | `cmd_logs` (2572), `_known_run_ids` (2478), `_select_run` (2537), `_chapter_run_ids` (2554), `_chapter_range` (2667), `_collect_events` (2672), `_printable` (2694), `_describe` (2701); `_log_jsonl` (2459) uses shared.read_jsonl only if D1 unified it, else keeps a local reader |
| commands/build.py | `cmd_build_epub` (2119) |
| commands/maintenance.py | `cmd_ping` (700), `_ping_err` (652), `_ping_key` (657), `_ping_one` (665), `cmd_util` (1547), `_print_replacement` (239) |
| commands/__init__.py | facade re-export of cmd_* (convenience only) |

**main() exception wiring — EXACT source order preserved (F3).** LLMFatal and
LLMExhausted subclass BOTH LLMError and PipelineError, so order is exit-code-
critical. Import `from lib.commands.support import CliError, _fail`,
`from lib import errors`, `from lib.llm import errors as llm_errors`,
`from lib.llm import consensus`. Catch in this order:
`CliError`→2, `llm_errors.LLMFatal`→3, `llm_errors.LLMExhausted`→4 (with the
retry_after_s hint), `errors.PipelineError`→2, `ValueError`→2,
`llm_errors.LLMError`→3, `KeyboardInterrupt`→130 (os._exit(130) if
consensus._ACTIVE_FANS), `OSError`→2. The 27 `set_defaults(func=...)` sites wire
through owning command submodule objects (`from lib.commands import status;
p.set_defaults(func=status.cmd_status)`); main() builds the parser at call time
so a swap on the owning module before main() takes effect.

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

**D3 facade re-export lists (convenience only, never call sites).** D3 facades
re-export LAZILY (PEP 562 `__getattr__`, verified deviation §8.29): eager package
inits provably break `import translate` because five moved modules name-bind
`fill`/`_lang_name` from a partially-initialized lib.pipeline. The name lists
below are preserved exactly; the mechanism is lazy, package init side-effect-free.
glossary/__init__ re-exports store's public API (load, save, find, search,
set_fields, merge_entries, retire, upsert, contextual, render_contextual,
count_in_text, count_term_in_chapters, seed, load_catalogue, empty,
unit_translation_warning, retired_sources) + balance.check + verify.verify_project/
investigate_faith/declined_terms/scan_chapter. review/__init__ re-exports
glossary.review_glossary/write_report/apply_fixes/command_for_finding +
notes.review_notes/audit_notes + fix.run_commands/parse_report + findings.*.
notes/__init__ re-exports tn.process/load_notes/save_notes/load_history +
recheck.recheck_chapters. story/__init__ re-exports recap.ensure_recap/
record_recap/regenerate_recap/load_state/story_part + profile.generate_profile +
styles.resolve_style/list_styles/load_style/parse_style_file. ebook/__init__
re-exports epub.build/run_epubcheck/chapter_md_to_xhtml + cover.ensure_cover/
generate_cover/scrape_image + assemble.assemble + autobuild.AutoBuildScheduler.

Retired module files (deleted, no stubs): pipeline.py, client.py,
logdashboard.py, consensus.py, glossary.py, balance.py, verify.py, review.py,
review_notes.py, fix.py, findings.py, tn.py, tn_recheck.py, story.py, profile.py,
styles.py, epub.py, cover.py, assemble.py, autobuild.py, logger.py, logreport.py.

---

## 4. Seam migration table (lookup module per swapped name)

Rule: tests import the NEW defining submodule as an object and swap the attribute
on it; the production caller under test imports that same object. Chained swaps
(`translate.pipeline.X`, `profile.client.chat`) migrate to the defining submodule
object directly. "call" rows are direct-call retargets (clause 5), not swaps.

| Name | Old lookup | New lookup | Kind | Suites |
|---|---|---|---|---|
| `_chat` | pipeline | pipeline.chat | swap | characters_flow, cleanup_flow, chunking, glossary_concurrent_edit, glossary_count, neighbor_context, overbind_autofix, patch_flow, pipeline_log_events, retry_feedback, speech_gate, **tn_recheck (:867 chained)** |
| `save_state` | pipeline | pipeline.state | swap | patch_flow |
| `load_state` | pipeline | pipeline.state | call | bom_tolerance |
| `_select_patch_targets` | pipeline | pipeline.patching | swap | patch_flow |
| `_build_patch_windows`,`_render_patch_windows`,`_render_patch_issues`,`_check_patch_response`,`_valid_patch_job` | pipeline | pipeline.patching | call | patch_targets, patch_flow |
| `_TOKEN_CAP_WARNED` | pipeline | pipeline.chunking | swap | cleanup_flow |
| `_pack_chunks`,`_line_output_cost`,`_escalated_cap`,`_check_translator_caps`,`_patch_max_tokens`,`_cited_lines` | pipeline | pipeline.chunking | call | chunking, cleanup_flow, token_cap_ceiling |
| `_gate_corpus`,`_GATE_CORPUS` | pipeline | pipeline.templates | swap/clear | glossary_count (:591/618/632/658/752/802) |
| `_cfg_value` | pipeline | pipeline.util | call | config_coerce, tn_recheck |
| `_apply_glossary_proposal`,`_glossary_terms_snapshot`,`_save_glossary_changes`,`apply_contexts`,`pending_context_terms`,`_contested_term`,`_record_term_declines`,`_shipped_revisions` | pipeline | pipeline.growth / templates | call | glossary_count, glossary_concurrent_edit, glossary_context, template_assets |
| `run_chapter` | pipeline | pipeline.chapter | swap | main_exit_codes, retry_lazy_clear (+ many call sites) |
| `run_range` | pipeline | pipeline.chapter | swap | **tn_recheck (:546 chained translate.pipeline.run_range)**; call: translate cmd_translate/cmd_retry |
| `parse_range` | pipeline | pipeline.util | call | translate, glossary_count, review_notes |
| `fill`,`_lang_name`,`_load_template`,`background_section`,`build_neighbor_section`,`_feedback_section` | pipeline | pipeline.templates | call/name-import | profile, review, review_notes, verify, tn_recheck, story, consensus, styles_assets, template_assets, neighbor_context |
| `PipelineError` | pipeline | lib.errors (alias) | except/identity | translate main, commands/glossary, config_coerce, fatal_provider_errors (:303 identity `pipeline.PipelineError is client._PipelineError`) |
| schemas/constants (TERMS_SCHEMA, NOTES_SCHEMA, VERDICT_SCHEMA, LEGACY_VERDICT_SCHEMA, PATCH_SCHEMA, CONTEXTS_SCHEMA, MIN_TRANSLATOR_MAX_TOKENS, HISTORY_FILE, _SKILL_TEMPLATES, PATCH_ESCALATION_REASONS, STAGES, STATE_VERSION, _KEY_RE) | pipeline | pipeline.schemas / templates / chunking / chapter / util per §3.2 | call | glossary_context, tn_categories, tn_recheck, token_cap_ceiling, template_assets, patch_flow |
| `chat` | consensus | llm.consensus | swap | overbind_autofix, patch_flow, regen_commands, verify, verify_cascade |
| `_ACTIVE_FANS` | consensus | llm.consensus | read | translate main |
| `chat` | client | llm.core | swap | consensus, log_routing, patch_flow, verify, **bom_tolerance (:361 profile.client.chat), glossary_review (:111 review.client.chat), profile_bounds (:74 profile_mod.client.chat), review_notes (:154/178/639 review_notes.client.chat)** |
| `resolve_model` | client | llm.probe | swap | consensus, **ping (:101)** |
| `probe` | client | llm.probe | swap | **ping (:101)** |
| `_MODEL_CACHE` | client | **llm.probe** | clear/read | client_cache (:173/201/240), sdk_transport (:280/288/363/371/380), anthropic_backend case f |
| `_openai_client` | client | llm.openai_backend | swap | anthropic_backend, client_cache, fatal_provider_errors, meta_contract, retry_policy, token_cap_ceiling |
| `_anthropic_client` | client | llm.anthropic_backend | swap | anthropic_backend, meta_contract |
| `_DEFAULT_RETRY` | client | llm.retry | swap | anthropic_backend, client_cache, fatal_provider_errors, meta_contract, sdk_transport |
| `time` (openai ladder) | client | llm.openai_backend.time | swap | client_cache, retry_policy |
| `time` (anthropic ladder) | client | llm.anthropic_backend.time | swap | anthropic_backend (install_anthropic cases, e.g. e8 :439) |
| `openai` (SDK) | client | llm.openai_backend.openai | swap | sdk_transport |
| `anthropic` (SDK) | client | llm.anthropic_backend.anthropic | swap | sdk_transport |
| `_PipelineError` | client | llm.errors (alias) | identity | fatal_provider_errors (:303) |
| `_run_path` | logger | logs.logger | swap | characters_flow, cleanup_flow, consensus, glossary_concurrent_edit, logs_cli, logger, log_report, log_dashboard, log_routing, overbind_autofix, patch_flow, pipeline_log_events, speech_gate, token_cap_ceiling, verify_cascade |
| `_resolve_flags` | logger | logs.logger | swap | logger |
| `STYLES_DIR` | styles | story.styles | swap | bom_tolerance |
| `subprocess` | fix | review.fix | swap | fix_guard |
| `_kill_tree`,`_REAP_TIMEOUT`,`_FINALIZE_WARN_S`,`_FINALIZE_POLL_S`,`subprocess`,`os` | autobuild | ebook.autobuild | swap | autobuild |
| `requests`,`time` | cover | ebook.cover | swap | cover (:95/292/374) |
| `os`,`subprocess`,`build` | epub | ebook.epub | swap | epub_build (:242/345/405 chained translate.epub.build) |
| `review_glossary`,`write_report` | review | review.glossary | swap | command_defaults |
| `search` | glossary | glossary.store | swap | command_defaults |
| `cmd_status` | translate | commands.status | swap | main_exit_codes |
| `cmd_review`,`cmd_review_fix` | translate | commands.review | swap/call | command_defaults |
| `_cmd_glossary_search` | translate | commands.glossary | call | command_defaults |
| `cmd_init`,`cmd_sync`,`cmd_sync_config` | translate | commands.init | call/name-import | **sync_config (:248/339/621/1021), init_reset (:47 from translate import cmd_init), near_miss (:40 cmd_sync), sync (:38 cmd_sync)** |
| `CliError` | translate | commands.support | name-import | sync (:38), main_exit_codes |
| `_confirm_template_refresh` | translate | commands.support | swap | migrate |
| `TEMPLATES_SRC_DIR`,`SKILL_ROOT` | translate | commands.support | swap | migrate, git, **sync_config (~20 sites :246/336-337/419-420/479/587/618-619/951/1017-1018)** |
| `_load_novel_info` | translate | commands.support | **call (not swap)** | bom_tolerance (:218 capture) |
| `_maybe_autobuild` | translate | commands.support | **call (not swap)** | epub_build (:408 capture) |
| `_build_parser` | translate | translate (unchanged) | swap | cli_doc |
| `save`,`_first_index` | characters | characters (flat) | swap | characters_flow, characters |
| `save_manifest`,`read_chapter` | project | project (flat) | swap | cleanup_flow, glossary_count |
| `_run`,`subprocess` | vcs | vcs (flat) | swap | git |

Non-seams (refuted, no migration): `sched._proc` (AutoBuildScheduler instance
attrs), `E.epub.write_epub` (ebooklib singleton, alias rewrite only),
`profile_mod.random.sample` (stdlib singleton).


---

## 5. Phase briefs (each embedded verbatim for the implementer)

Every phase: implement ONCE in the isolated checkout; implementer never runs
gates; orchestrator runs them live (§6). Each phase ends green and committed
before the next. Doc mirrors + comment cleanup of moved modules ride with the
phase. Strip prose `#` comments from every module you move/create; relocate
load-bearing rationale to docstrings or doc mirrors (never re-add as comments).

### D1 — logs package + shared helpers

**Scope:** establish the package pattern with the lowest-risk domain.

**File ops:**
- Create lib/logs/__init__.py (facade), lib/logs/logger.py (move whole
  lib/logger.py), lib/logs/report.py (move whole lib/logreport.py; keeps its OWN
  `_esc` quote=False).
- Create lib/logs/shared.py: `_usage_tokens` (verified identical across
  logdashboard/logreport) and `read_jsonl` ONLY IF the three readers
  (logdashboard._rows errors="replace"+Iterator; logreport._read_jsonl strict+
  Iterator; translate._log_jsonl strict+list) are verified identical in tolerance
  AND return type. They are NOT all identical (F6): at most unify the two strict
  Iterator readers if their bodies match; keep _rows (replace tolerance) and
  _log_jsonl (list return) domain-local unless a return-type-preserving unification
  is verified. **No suite pins these readers** (test_bom_tolerance covers none —
  F6); if unified, add a targeted tolerance/return-type test; else keep separate.
- **`_esc` is NOT shared across domains (F1):** ONE `_esc` (quote=True) lives in
  dashboard/collect.py; render.py calls `collect._esc` via the module object (no
  second copy — the goal consolidates exact duplicates). report.py keeps its OWN
  `_esc` (quote=False). Do not merge the quote=True and quote=False variants.
- Create lib/logs/dashboard/__init__.py (write facade), collect.py, render.py per
  §3.4 INCLUDING all constants. **Re-base `DASHBOARD_DIR`'s `__file__` parent
  count** to the new depth (dashboard/collect.py or __init__.py is deeper than
  lib/logdashboard.py); compute the skill-root anchor correctly and update
  test_log_dashboard:1465-1479 (__file__/assets/source-text assertions) in lockstep.
  **Case 28c must scan ALL dashboard module sources (collect.py + render.py +
  __init__.py) for the inlined CSS/JS literals, not one file** — the split must not
  weaken the regression guard (render.py's _asset is the likeliest re-inlining site).
- lib/text.py: create ONLY if a verified-identical helper pair exists.
  `_oneline` is NOT identical (F5) — client._oneline stays in llm/core.py (D2),
  characters._oneline stays flat. So text.py is NOT created in D1 unless another
  verified pair emerges; it is optional in the domain map.
- Case-by-case, default KEEP SEPARATE: `_strip_fence` vs `_strip_fences`;
  `contextual` (glossary vs characters — characters.contextual DELEGATES to
  glossary.contextual, so it is a caller, not a duplicate). Record verdicts.
- Delete lib/logdashboard.py, lib/logreport.py, lib/logger.py.

**Import rewrites:** every caller of logger/logreport/logdashboard (translate,
pipeline, consensus, verify, story, tn_recheck, review*.py, tests) imports the new
logs.* defining submodule objects.

**Seam migrations (§4):** logger._run_path/_resolve_flags -> logs.logger.
test_log_dashboard's ~40 references are DIRECT CALLS (call-site retargets to
dashboard.collect/render), NOT swaps; its only swap is logger._run_path (F21).

**Doc mirrors:** file-formats.md, SKILL.md, README.md, maintenance.md (logs
surfaces), **AGENTS.md:65-66** (clock-race paragraph: logger._start_run ->
logs.logger._start_run; logdashboard.collect -> logs.dashboard.collect).

**Acceptance:** gate green ×2; test_log_dashboard, test_logger, test_log_report,
test_log_routing, test_logs_cli green; dashboard HTML byte-shape unchanged;
DASHBOARD_DIR resolves to the same assets/dashboard path.

**Steps:**
- [ ] Create logs package; move logger.py; rewrite callers; migrate logger seams; strip moved prose comments.
- [ ] Move logreport.py -> logs/report.py (keep own _esc); create logs/shared.py (_usage_tokens; read_jsonl only if verified); rewrite callers.
- [ ] Split logdashboard.py -> dashboard/collect.py + render.py + write facade incl constants; re-base DASHBOARD_DIR __file__; retarget test_log_dashboard calls + assertions.
- [ ] Record case-by-case verdicts (_esc separate, _strip_fence, contextual, _oneline, read_jsonl) in ledger.
- [ ] Delete old files; doc-mirror sweep incl AGENTS.md.
- [ ] Orchestrator: gate ×2 + isolation verify; commit checkout.

**Commit:** `D1: logs package; dashboard collect/render split; shared _usage_tokens; _esc kept domain-local`

### D2 — llm package

**Scope:** split client.py; move consensus.py. Provider resolution touched ->
copy config.local.json into the checkout at bootstrap.

**File ops:** create lib/llm/ per §3.3 (errors incl _PipelineError alias, retry,
core incl domain-local _oneline, openai_backend, anthropic_backend, probe incl
_MODEL_CACHE, extract, consensus, __init__ facade). core.chat looks up
retry._DEFAULT_RETRY and dispatches to backends via module objects. Each backend
keeps its OWN time/SDK binding. _MODEL_CACHE lives in probe.py beside resolve_model
(F11). Delete lib/client.py, lib/consensus.py.

**Import rewrites:** pipeline._chat -> llm.consensus; translate main exception
wiring -> llm.errors + lib.errors (exact order §3.5); verify/story/tn_recheck/
review/review_notes and every client/consensus caller import the new llm.*
defining submodule objects. Internal calls use module objects (core.chat ->
backends; consensus.chat -> core.chat).

**Seam migrations (§4):** all client.*/consensus.* rows. Per-suite time:
client_cache/retry_policy -> llm.openai_backend.time; anthropic_backend
install_anthropic (e8) -> llm.anthropic_backend.time. _MODEL_CACHE ->
llm.probe._MODEL_CACHE (client_cache/sdk_transport/anthropic case f). The 4
chained client.chat suites (bom_tolerance/glossary_review/profile_bounds/
review_notes) migrate to llm.core.chat. probe/resolve_model ping swaps ->
llm.probe. _PipelineError identity (fatal_provider_errors:303) preserved via
llm.errors alias.

**Doc mirrors:** file-formats.md provider/client paths; SKILL.md/README.md;
**config.local.EXAMPLES.md mandatory** (client.chat:183, consensus.chat:272,
consensus.py:374, lib/client.py:151/324/335).

**Acceptance:** gate green ×2; test_anthropic_backend, test_sdk_transport,
test_client_cache, test_retry_policy, test_fatal_provider_errors, test_ping,
test_consensus, test_meta_contract, test_token_cap_ceiling, test_log_routing green.

**Steps:**
- [ ] Create llm/errors.py (incl _PipelineError alias) + retry.py.
- [ ] Create core.py (chat dispatch, cap/auth/url, domain-local _oneline); wire retry+backends via module objects.
- [ ] Create openai_backend.py + anthropic_backend.py (own time/SDK binding).
- [ ] Create probe.py (resolve_model/probe/_MODEL_CACHE) + extract.py.
- [ ] Move consensus.py -> llm/consensus.py; facade; rewrite callers.
- [ ] Migrate client/consensus seams (per-backend time, chained chat, _MODEL_CACHE, probe); delete old files; doc sweep incl EXAMPLES.md; strip moved comments.
- [ ] Orchestrator: gate ×2 + isolation verify; commit.

**Commit:** `D2: llm package — backends, retry, core, probe(_MODEL_CACHE), extract, consensus`

### D3 — domain moves (glossary, review, notes, story, ebook)

**Scope:** whole-file moves per §3.6 + facades; characters.py stays flat.

**File ops:** create the five packages, move files per §3.6, facade re-export
lists per §3.6. characters.py NOT moved. Update calibrate_speech.py import:
`from lib import findings, project` -> `from lib.review import findings` +
`from lib import project`. Case-by-case dedup default KEEP SEPARATE:
`_finding` is NOT a duplicate (F25 — findings._finding(check,index) vs
review._finding(entry,kind,severity,reason,**extras)); keep separate.
`_model_findings`/ `write_report` scaffolding (review vs review_notes) only if
verified identical. Record verdicts.

**Import rewrites (F7):** every caller imports the new defining submodule
objects. **Explicitly include the flat/moved modules' own imports:**
replace.py:18 `from lib import balance, glossary, project` -> balance becomes
glossary.balance (rewrite to `from lib.glossary import balance`); glossary.py:37
imports balance (internal to glossary package); characters.py:32 `from lib import
glossary, project` + :193 glossary.contextual -> `from lib.glossary import store`
and store.contextual (characters stays flat but its glossary import rewrites).
lib/__init__.py is empty, so deleting balance.py/glossary.py breaks any
`from lib import balance/glossary` not rewritten.

**Seam migrations (§4):** review.review_glossary/write_report -> review.glossary;
glossary.search -> glossary.store; fix.subprocess -> review.fix; styles.STYLES_DIR
-> story.styles; autobuild.* -> ebook.autobuild; **cover.requests/cover.time ->
ebook.cover; epub.os/epub.subprocess/epub.build -> ebook.epub** (F10);
characters/project/vcs unchanged.

**Doc mirrors:** maintenance.md (review/fix/glossary paths), file-formats.md,
ingestion.md, SKILL.md/README.md.

**Acceptance:** gate green ×2; **calibrate_speech.py --help exits 0**;
test_glossary_*, test_review_*, test_fix_guard, test_characters*, test_epub_*,
test_cover, test_autobuild, test_bom_tolerance, test_styles_assets,
test_catalogues, test_replace, test_scoped_replace green.

**Steps:**
- [ ] Create glossary/ (store/balance/verify) + facade; rewrite callers incl replace.py/characters.py/glossary.py imports; migrate glossary.search seam.
- [ ] Create review/ (glossary/notes/fix/findings) + facade; rewrite callers; migrate review/fix seams; record _finding/_model_findings verdicts.
- [ ] Create notes/, story/, ebook/ + facades; rewrite callers; migrate styles/autobuild/cover/epub seams.
- [ ] Update calibrate_speech.py import; run --help smoke in checkout.
- [ ] Delete old files; doc sweep; strip moved comments.
- [ ] Orchestrator: gate ×2 + calibrate smoke + isolation verify; commit.

**Commit:** `D3: glossary/review/notes/story/ebook packages; characters flat for v021; cover/epub seams migrated`

### D4 — pipeline leaves

**Scope:** extract leaf domains from pipeline.py; `_run_chapter` stays WHOLE.

**File ops:** create lib/pipeline/ per §3.2 (chat, util, state, templates incl
_gate_corpus/_GATE_CORPUS/_SKILL_TEMPLATES/HISTORY_FILE, chunking, patching,
schemas, events, chapter, __init__ facade). chapter.py holds run_chapter,
_run_chapter (whole), run_range, _chapter_subject, STAGES, _STAGE_IDX,
_REFUSAL_FLOOR, _check_refusal_rate, and the growth functions (move to growth.py
in D5). **Re-base `_SKILL_TEMPLATES`'s `__file__` parent count** to the new
templates.py depth; update test_template_assets assertions. Delete lib/pipeline.py.

**Import rewrites (F4/F9):** rewrite EVERY `pipeline.X` access in scripts/ AND
tests/ to `pipeline.<submodule>.X` per the §3.2 exhaustive table, and every
`from lib.pipeline import name` to the defining submodule. Explicitly include:
profile/review/review_notes/verify (`_lang_name, fill`), tn_recheck (fill,
NOTES_SCHEMA, _cfg_value, background_section, _lang_name, **_chat**), story
(**_chat**, _load_template, fill, _lang_name), consensus (_load_template, fill),
translate (load_state, parse_range, run_range, _load_template, glossary growth
functions, fill, _chat, CONTEXTS_SCHEMA, PipelineError). Non-swapped names may
name-import from the defining submodule; swapped names use module objects.

**Seam migrations (§4):** pipeline._chat -> pipeline.chat (incl tn_recheck:867
chained); save_state/load_state -> pipeline.state; _select_patch_targets +
patch helpers -> pipeline.patching; _TOKEN_CAP_WARNED + chunk helpers ->
pipeline.chunking; _gate_corpus/_GATE_CORPUS -> pipeline.templates; run_chapter/
run_range -> pipeline.chapter (incl tn_recheck:546 chained run_range); growth
helpers -> pipeline.growth; schemas/constants -> per §3.2.

**Doc mirrors:** file-formats.md pipeline paths (incl _load_template:249,
_escalated_cap:1271); SKILL.md/README.md.

**Acceptance:** gate green ×2; test_patch_flow, test_patch_targets, test_chunking,
test_token_cap_ceiling, test_neighbor_context, test_cleanup_flow,
test_glossary_count, test_glossary_context, test_config_coerce,
test_template_assets, test_tn_recheck, test_tn_categories green;
gen_cli_doc.py --check no diff.

**Steps:**
- [ ] Create chat/util/state/schemas; move mapped names.
- [ ] Create templates (incl _gate_corpus/_GATE_CORPUS; re-base _SKILL_TEMPLATES) + chunking + patching + events.
- [ ] Create chapter.py (run_chapter/_run_chapter whole/run_range/growth/_check_refusal_rate); wire leaves via module objects.
- [ ] Create facade; rewrite EVERY pipeline.X access in scripts+tests per §3.2; migrate seams.
- [ ] Delete pipeline.py; doc sweep; strip moved comments.
- [ ] Orchestrator: gate ×2 + cli --check + isolation verify; commit.

**Commit:** `D4: pipeline package leaves; exhaustive caller rewrite; _gate_corpus + __file__ anchors re-based`

### D5 — pipeline core (behavior-risk peak; deepest audit)

**Scope:** extract growth.py; decompose `_run_chapter` into context.py +
stages.py while **preserving the source loop control flow VERBATIM** (F2). ZERO
behavior change is the bar.

**Control-flow preservation (F2 — the critical correction):** chapter.py keeps
the EXACT source loop (pipeline.py:2291-3008), NOT a uniform for-each. The guard
sequence is heterogeneous and must be reproduced verbatim:
- TRANSLATE: `if start_idx <= _STAGE_IDX["TRANSLATE"]:` (no failed_stage guard).
- After TRANSLATE: `lines=[]; balance_signals=[]; pending_cleanup=None;
  if failed_stage is None: lines=list(state["lines"] or [])`.
- VALIDATE/BALANCE: `if failed_stage is None and start_idx <= _STAGE_IDX[X]:`.
- Pre-FAITH init: `investigation=None; faith_rejected=False; faith_errored=False;
  faith_verdict=None; feedback_mark=len(state["feedback"])`.
- FAITH: `if failed_stage is None and start_idx <= _STAGE_IDX["FAITH"]:` then the
  post-stage_exit `if faith_rejected:` block (overbind/whipsaw may RETURN
  needs-review; _select_patch_targets; if targets: set state["patch"],
  state["stage"]="PATCH", save, `count_attempt=False; continue`).
- PATCH-disabled: `if failed_stage is None and start_idx == _STAGE_IDX["PATCH"]
  and (not faith_anchored or _patching_disabled(cfg) or patch_round() >=
  int(_cfg_value(cfg,"patch_max_attempts"))):` -> escalation, failed_stage="FAITH".
- PATCH: `if failed_stage is None and start_idx == _STAGE_IDX["PATCH"]:` (EQUALITY);
  if applied: state["stage"]="VALIDATE", save, `count_attempt=False; continue`;
  else escalation -> failed_stage="FAITH".
- GLOSSARY_EXPAND: `<=` guard. CHARACTER_UPDATE: `<=` guard **AND
  characters_enabled**. TN_GENERATE/TN_DEDUP: `<=` guards. ASSEMBLE:
  `if failed_stage is None:` (no start_idx) -> return translated.
- Failure tail: verbatim.
The two `count_attempt=False; continue` restarts (FAITH->PATCH, PATCH->VALIDATE)
stay in chapter.py's loop. `start_idx` recomputed each iteration from
state["stage"].

**Decomposition method:** extract each stage BODY (stage_enter through stage_exit)
into stages.py functions `translate(run)/validate(run)/balance(run)/faith(run)/
patch(run)/glossary_expand(run)/character_update(run)/tn_generate(run)/
tn_dedup(run)/assemble(run)`. The post-FAITH `if faith_rejected:` block, the
PATCH-disabled guard, the post-PATCH applied/escalation logic, the guards, the
continues, and the failure tail STAY in chapter.py (control flow, not stage body).
Stage functions WRITE the cross-stage locals to run attributes (`run.failed_stage`,
`run.lines`, `run.balance_signals`, `run.pending_cleanup`, `run.investigation`,
`run.faith_rejected`, `run.faith_errored`, `run.faith_verdict`, `run.feedback_mark`,
`run.g`, `run.patched`/`run.escalation`/`run.escalation_detail`); chapter.py's guards
and post-blocks READ them from the run attributes (e.g. `if run.failed_stage is None`),
NOT from stale loop-head locals. A guard reading a stale local would let a failed
stage fall through into the next stage (delta finding D3).

**ChapterRun (context.py):** constructor args project_dir, file, cfg, force,
paths, manifest, entry, tag, verify_on_faith. `prepare()` computes setup
attributes (verbatim 2032-2170): stem, state (load+normalize: stage validation,
version migration, PATCH rescue, resume reset), stages_run=[], attempts_run=0,
source_lines, fm, body_for_counts, chapter_order, templates_dir, tpl_translation/
glossary_expand/glossary_merge/glossary_cleanup/faithfulness/tn_generate,
faith_anchored, max_attempts, g, characters_enabled, char_data, char_reason,
novel_info, style_summary, style_profile, novel_background, prev_recap,
recap_section, neighbor_section. Cross-stage locals carried as attributes,
initialized at the EXACT source points: lines/balance_signals/pending_cleanup
(post-TRANSLATE), investigation/faith_rejected/faith_errored/faith_verdict/
feedback_mark (pre-FAITH), failed_stage/patch_escalated/start_idx/count_attempt/
glossary_str/char_pairs/char_section (loop head). Methods = verbatim closures:
advance, patch_round, stage_enter, stage_exit, log_gate, log_escalation,
log_result, log_chunk, log_feedback, balance_signals_section, build_ctx.

**growth.py:** the 15 growth functions move out of chapter.py.

**Docstring + annotation fix (F19):** `_run_chapter` returns the 4-tuple
(outcome, state, stages_run, attempts_run); fix BOTH the stale 3-tuple docstring
AND the `-> tuple[str, dict, list[str]]` annotation.

**Equivalence oracle (F14):** BEFORE decomposition, capture golden traces from the
pre-D5 pipeline on representative scripted chapters (success, FAITH-reject->patch
->resolve, patch-escalate->retry, whipsaw->needs-review, overbind-retire,
multi-chunk resume, fatal/exhausted): the full logger event sequence, state
transitions, attempt/patch budgets, and prompt bytes. AFTER decomposition, assert
the new pipeline produces IDENTICAL traces. This is the decidable zero-behavior-
change evidence beyond suite-green. Add it as a test (mutation-prove it: break a
stage guard, confirm red, restore).

**Module-object calls:** stages call chat._chat via the chat object; growth calls
chat/state via objects; ChapterRun methods call logs.logger.log_event via the
object. No name-imports of swapped helpers.

**Acceptance:** gate green ×2 PLUS the equivalence oracle PLUS event-order/budget
suites: test_pipeline_log_events, test_patch_flow, test_retry_feedback,
test_overbind_autofix, test_cleanup_flow, test_characters_flow, test_chunking,
test_token_cap_ceiling, test_neighbor_context, test_retry_policy,
test_fatal_provider_errors, test_status_degrade, test_speech_gate,
test_glossary_concurrent_edit green. Deepest audit: event-order, budget,
equivalence, seam-integrity lenses.

**Steps:**
- [ ] Capture golden equivalence traces from pre-D5 pipeline (scripted chapters above).
- [ ] Extract growth.py; rewrite chapter.py callers; migrate growth seams.
- [ ] Create context.py ChapterRun (fields + methods); move setup + closures verbatim.
- [ ] Create stages.py; extract stage BODIES verbatim; keep guards/post-blocks/continues/failure-tail in chapter.py.
- [ ] Fix docstring + annotation; wire equivalence oracle test; mutation-prove it.
- [ ] Migrate remaining seams; orchestrator: gate ×2 + equivalence + event-order + isolation verify; commit.

**Commit:** `D5: decompose _run_chapter (verbatim loop preserved) + growth extraction; equivalence oracle`

### D6 — commands package + thin entry

**Scope:** move command implementations out of translate.py; rewire parser;
break the commands↔translate cycle (F8); preserve exact catch order (F3).

**File ops:** create lib/commands/ per §3.5. **CliError/_fail move to
commands/support.py**; support.py derives SKILL_ROOT/ASSETS_DIR/CATALOGUES_DIR/
TEMPLATES_SRC_DIR independently from its own __file__ (NOT translate.SCRIPT_DIR).
translate.py keeps bootstrap, _build_parser, resolve_project_dir, main; imports
CliError/_fail from commands.support. commands import support (never translate) ->
no cycle. The 27 set_defaults wire through owning submodule objects. main()
exception wiring uses the EXACT §3.5 order. commands/logs.py uses
logs.shared.read_jsonl only if D1 unified it.

**Seam migrations (§4):** translate.cmd_status -> commands.status; cmd_review/
cmd_review_fix -> commands.review; _cmd_glossary_search -> commands.glossary;
cmd_init/cmd_sync/cmd_sync_config -> commands.init (incl name-imports in
init_reset/near_miss/sync); CliError -> commands.support (sync name-import);
_confirm_template_refresh/TEMPLATES_SRC_DIR/SKILL_ROOT/_load_novel_info/
_maybe_autobuild -> commands.support (incl **test_sync_config ~20 SKILL_ROOT/
TEMPLATES_SRC_DIR swaps**); _build_parser stays translate.

**Doc mirrors:** SKILL.md/README.md module mentions; file-formats.md paths;
maintenance.md. cli.md must NOT change.

**Acceptance:** gate green ×2; gen_cli_doc.py --check no diff; test_cli_doc,
test_command_defaults, test_main_exit_codes, test_parser_project, test_migrate,
test_git, test_epub_build, test_bom_tolerance, **test_sync_config,
test_init_reset, test_near_miss, test_sync** green. Final full-gate re-runs +
doc-sweep re-read close the campaign.

**Steps:**
- [ ] Create commands/support.py (CliError/_fail + independently-derived constants + shared helpers); migrate support seams incl sync_config.
- [ ] Create command family modules; move cmd_* VERBATIM per §3.5 (cmd_init NOT decomposed — §8.23/§8.36: no cmd_init oracle, the zero-behavior-change bar pins verbatim); migrate cmd seams incl init_reset/near_miss/sync name-imports.
- [ ] Rewire _build_parser via submodule objects; main() exact catch order; slim translate.py.
- [ ] Doc sweep; strip moved comments.
- [ ] Orchestrator: gate ×2 + cli --check + isolation verify; commit.

**Commit:** `D6: commands package; cycle broken; exact catch order; translate.py reduced to parser+main+bootstrap`

---

## 6. Verification protocol (per workflows/verification-loop.md)

**P1 — one static audit round:** DONE (five lenses; ledger records findings,
dispositions, refutations). Plan amended accordingly. A delta-only re-audit of
the structural amendments (D5 redesign, §3.2 exhaustive mapping, §4 expansion,
D6 cycle/catch-order) runs before P2. No second full static round.

**P2 — bootstrap:**
```sh
git worktree add D:/Repos/vibed/translate-skill-wt-domain-refactor -b scratch/domain-refactor
```
Commit PLAN/AUDIT/spec on the scratch branch. Copy novel-translator/config.local.json
into the checkout for D2+. Record baseline:
`python workflows/check_isolation.py --record --repo D:/Repos/vibed/translate-skill`.
Vacuous-green probe: a real suite by absolute path from an unrelated cwd passes;
a nonexistent suite exits 2.

**Gate (orchestrator runs live, never implementer):**
`uv run <checkout-abs>/tests/run_all.py` (every tests/test_*.py suite; ~65s).
Run >=2× per phase (clock-race rule). Fix loop cap 5; not green after cap = round
fails loudly, audit skipped.

**Isolation:** check_isolation.py --verify before AND after every phase; exit 1 =
contamination, round invalid.

**Roles (model passed explicitly at every dispatch):**
- Implementer / fixer / test-author: `minimax/MiniMax-M3.1-Flash-Preview`.
- Auditor / confirmer: `minimax/MiniMax-M4` (effort `on`). If minimax quota is
  exhausted, fall back to the session model qwen4-max (maintainer-authorized) and
  record the deviation.

**Lenses per round:** goal-conformance, conventions, correctness-and-security,
PLUS seam-integrity (every §4 name resolves to its lookup module; every production
caller under test imports that object; no vacuous swap) and CLI-byte-identity.
D5 adds event-order/budget/equivalence lenses. Auditors test against the §0 pinned
goal + AGENTS.md, never plan internal consistency.

**Ledger:** findings, dispositions, live evidence (command, exit code, excerpt)
per round. Plan claims invalidated by evidence -> amend + record verified
deviation. Commit checkout after each green round.

**Dn:** whole-branch diff audit against base + manual walkthrough.

---

## 7. Landing (P4)

- cli.md needs no regeneration (parser identical).
- `git merge --ff-only scratch/domain-refactor`
- **Run the gate in the MAIN tree after merge** (catches machine-local-state defects).
- `git worktree remove D:/Repos/vibed/translate-skill-wt-domain-refactor`
- `git branch -d scratch/domain-refactor`
- Final on main: gate ×2; doc-sweep re-read; grep sweep for retired files (§0.5);
  confirm moved modules comment-clean; confirm §3 domain map exists.

---

## 8. Decisions & verified deviations

| # | Decision | Evidence |
|---|---|---|
| 1 | characters.py stays flat, NOT in story/ | frozen v021.py:58 imports lib.characters |
| 2 | backends named openai_backend.py/anthropic_backend.py | avoids llm.openai.openai SDK shadowing |
| 3 | pipeline adds chat/util/context/stages; range helpers in util | _chat is the universal injection seam; ChapterRun substantial |
| 4 | calibrate_speech.py import follows findings; explicit --help smoke | no run_all suite imports it |
| 5 | ALL cross-module access via defining submodule objects; facades re-export-only, never call sites | keeps every swap live; no facade-vacuity trap (seam rule §2) |
| 6 | _run_chapter docstring AND return annotation fixed to 4-tuple in D5 | returns at 2129/2689/2965/3005 are 4-tuples; annotation was 3-tuple |
| 7 | lib/text.py OPTIONAL; _oneline NOT identical (client 200-cap/any-object vs characters non-string->""/no-cap); stays domain-local | client.py:179 vs characters.py:50 (F5) |
| 8 | mock_server.py stdlib-only; review-e2e data+README driving unchanged CLI | grep verified |
| 9 | `_esc` NOT consolidated: dashboard quote=True vs report quote=False; both domain-local | logdashboard.py:99 vs logreport.py:39 (F1) |
| 10 | `_finding` NOT a duplicate (different signatures); keep separate | findings.py:113 vs review.py:58 (F25) |
| 11 | read_jsonl unification CONDITIONAL on verified tolerance+return type; no suite pins the readers; add targeted test if unified | _rows errors="replace"+Iterator vs strict+list (F6) |
| 12 | D5 preserves source loop VERBATIM (heterogeneous guards, ==PATCH, two count_attempt=False continues, cross-stage local init order); only stage bodies extract; equivalence oracle added | pipeline.py:2291-3008 (F2/F14) |
| 13 | main() exact catch order pinned (LLMFatal/LLMExhausted before PipelineError; both subclass it) | client.py:44/66; translate.py:2724-2760 (F3) |
| 14 | CliError/_fail move to commands/support.py; support derives SKILL_ROOT independently -> no commands↔translate cycle | translate.py cmd deps (F8) |
| 15 | _MODEL_CACHE moves to llm/probe.py beside resolve_model (its only user) | client.py:93/418/419/445 (F11) |
| 16 | FOUR __file__ anchors re-based: pipeline._SKILL_TEMPLATES (611), logdashboard.DASHBOARD_DIR (61), autobuild._SCRIPT_PATH (30, gate-invisible), styles.STYLES_DIR (7); test assertions re-base | delta re-audit found two un-listed anchors (F12 extended) |
| 17 | _gate_corpus/_GATE_CORPUS mapped to pipeline.templates; seam row added | pipeline.py:671/674; test_glossary_count (F9) |
| 18 | Comment ban scoped to refactor-touched code; moved modules cleaned; baseline debt in untouched flat files (config.py:60-80) recorded, out of scope | convention+goal-testability lenses (F13) |
| 19 | `# noqa` permitted as functional tool-parsed construct (deviation from AGENTS.md literal list, consistent with its rationale; baseline calibrate_speech.py:34 uses it) | goal-testability (F20) |
| 20 | AGENTS.md clock-race paragraph + config.local.EXAMPLES.md added to mirror sweeps | AGENTS.md:65-66; EXAMPLES.md:183/272/374 (F17/F18) |
| 21 | v009.py:10 docstring names pipeline._escalated_cap; frozen, cannot clean — cosmetic doc rot, no runtime break (v009 imports only common) | feasibility (F23) |
| 22 | Audit model MiniMax-M4 (effort on) from 2026-12-10; P1 and D3 ran on qwen4-max fallback due to minimax quota exhaustion (2056). Fallback mechanism: vt-auditor agent config PINS M4, so omitting model does NOT fall back — dispatch must pass the explicit session key custom_provider:alibaba-token-plan/qwen4-max (different token plan; keeps inherited effort) | maintainer directive; ledger model-deviation section |
| 23 | client backends + logdashboard collect/render split at MODULE level (not function level); only _run_chapter (D5) gets function-level decomposition. cmd_init (D6) moved VERBATIM — decomposition DROPPED (§8.36: no cmd_init equivalence oracle, decomposition unverifiable against zero-behavior-change; §3.5 exhaustive map pins verbatim; resolves the former §5-step-vs-§3.5 conflict) | consistent with approved spec (F24); D6 amendment pins cmd_init verbatim |
| 24 | Gate bar is "no NEW failures vs base", not literal all-green: test_fix_guard 10e/10f + test_parser_project (~20 checks) fail identically on base 7fd652e (Windows temp short-path R:\Temp vs C:\PROGRA~3\Temp), environmental, out of scope | D1 gate 71 passed/2 failed; both confirmed on base (orchestrator ran both suites on main tree) |
| 25 | D2: facade probe() re-export OMITTED — a function re-export shadows the llm.probe submodule attribute on the package, so "from lib.llm import probe" binds the function and breaks the production ping path (translate.py:677/688) and test_ping swaps; seam rule outranks the convenience facade list; collision unique to probe | M4 seams audit ACCEPT with empirical temp-package reproduction; conformance audit confirms facade imports benign |
| 26 | D2: constants unassigned in §3.3 placed — _CHAT_TIMEOUT/_THINK_BLOCK_RE/_GUIDED_UNSUPPORTED_RE -> core.py; _MODELS_TIMEOUT -> probe.py; _PAIRS/_FENCE_RE -> extract.py; single definitions, call-time module-object reads | AST inventory: every name landed once, constants live-verified equal to base |
| 27 | D2 behavior-neutral rewrites verified: probe.resolve_model default arg literal "openai" (= core._OPENAI_PROTOCOL value; avoids import-time cross-module read under core<->backends cycle); consensus local list errors -> errors_list; config.py/errors.py docstring-only edits (+ one stale comment text config.py:77); check labels renamed (consensus f1, verify i5); retry_lazy_clear noqa preload retarget (no-op both directions) | 24-scenario live differential byte-identical; zero added executable logic; dual-tree check counts identical |
| 28 | D2 implementer defect caught by gate and fixed (fix 1/5): _THINK_BLOCK_RE corrupted during file write (angle brackets -> backticks), strip no-opped on both backends; orchestrator restored base regex byte-for-byte; ALL constants then byte-compared. Incidental baseline doc fix: EXAMPLES.md ".get()" -> getattr (pre-existing inaccuracy). 14 doubled-prefix prose strings llm.llm_consensus.chat -> llm.consensus.chat swept in 5 suites | pre-fix gate 70/3 3738; post-fix x2 71/2 3739; both M4 audits clean; 5 touched suites re-run green post-sweep |
| 29 | D3 facades re-export LAZILY (PEP 562 __getattr__) instead of D1/D2 eager imports — ACCEPTED by both audit lenses: eager inits independently reproduced ImportError ('_lang_name' from partially initialized lib.pipeline) on the REAL code via two chains (translate->pipeline->ebook->notes->story->profile:12; lib.pipeline->characters->glossary->verify:88). §3.6 pins name lists, not eagerness; lists preserved exactly (22/21/5/10/7 = 65 re-exports); package init side-effect-free; 245/245 identity checks; 23 standalone + 7 combined import orders pass. D4's rewrite of the fill/_lang_name name-bindings does not require reverting to eager |
| 30 | D3 verified-neutral rewrites: ebook facade omits assemble function re-export (submodule collision, §8.25 precedent); fix.py RELATIVE import "from . import balance, glossary, review" (:37) rewritten to absolute defining-submodule imports (orchestrator's ^from-lib map missed it; implementer sweep caught it; binding identity live-verified); local-name aliasing (store as glossary etc.) binds defining submodules, usage text preserved; story/recap.py docstring factual fix tn_recheck.default_chat -> notes.recheck.make_chat; dedup _finding/_model_findings/write_report all KEEP SEPARATE (genuinely different). Regex count note: implementer said 25, auditor's syntactic count 23 — immaterial, base==new equality holds | zero-diff live differential across 16 case groups + full constant dumps; AST inventory dropped/added empty; gate x2 71/2 3739 |
| 31 | D4 implementer defect class caught by gate and fixed (fix 1/5): PYTHON NAME SHADOWING — prefix rewrites resolved to locals/params/nested defs named chat/state/templates (recheck.make_chat nested def chat; translate cmd_status state = state.load_state; bom_tolerance tuple target + case_5 templates Path; overbind run() chat parameter; tn_recheck chat locals). 12 hits in 5 files via AST scope sweep (1453 scopes); fixed with import aliases ONLY (state_mod/chat_mod/templates_mod), zero locals renamed; fixer artifact state_mod_mod caught by post-fix read; independent auditor re-sweep (1524 scopes, stronger rule) 0 hits/0 suspects. LESSON PINNED FOR D5/D6: prefix rewrites require an AST scope/shadowing sweep — token-level audits cannot see scope semantics | pre-fix gate 66/7 3544; post-fix x2 71/2 3739; make_chat closure co_names evidence; both audits clean |
| 32 | D4 verified deviations: state_mod/chat_mod/templates_mod aliases bind the same defining objects (seams intact); consensus.py except rewired to function-local lib.errors import (§4 new lookup); translate keeps except pipeline.PipelineError x3 (1640/1724/2748) via facade alias until D6; unused pipeline package bindings dropped from verify/review-glossary/review-notes/recheck/profile; errors.py/llm-errors.py/five D3-facade docstring accuracy updates (cycle claims re-verified post-D4); growth-in-chapter D4 pin confirmed (15 functions, no growth.py); facade 62 names = 61 re-exports + PipelineError; pre-existing prose comments in 4 test files recorded as baseline (§8.18), comment multiset diff added=[] | both audits clean; conformance: zero body diffs incl _run_chapter whole, 296 live differential checks incl end-to-end run_chapter 70/0 (PATCH round fired, full retry, chunked, fail-fast); seams: 430 accesses/83 swaps zero mismatches, 26 import orders |
| 33 | D5 pipeline core decomposition: growth.py (15 functions byte-identical), context.py (ChapterRun: prepare + 11 verbatim closures), stages.py (10 stage bodies), chapter.py keeps the VERBATIM heterogeneous loop reading run attributes. Accepted deviations (audit-signed): extra run carriers run.pairs (loop head) + run.targets/patch_index/patch_budget/job (PATCH-body locals consumed post-PATCH), initialized at EXACT source points; prepare() returns the empty-source early-outcome string, _run_chapter reconstructs the exact 4-tuple; function-local chapter imports in context.prepare (STAGES/_STAGE_IDX) + stages.validate (_check_refusal_rate) break the package cycle; stages.py aliases balance_mod/assemble_mod (stage-function name collisions, §8.25); prose-only stale-doc micro-fixes (glossary/verify.py:746 + 3 suite docstrings) + unused chapter import dropped from test_glossary_context. F19 4-tuple annotation+docstring fixed | M4 lens 1 verbatim: loop skeleton identical except 4 sanctioned PATCH-preamble lines moved to stages.patch; all 11 closures diff=0; attribute-vs-local audit every cross-stage write is run.X, per-stage write/read sets match base; growth byte-identical; 3 out-of-fixture differentials byte-identical (two_patch_rounds 1852 / validate_fail_then_ok 705 / resume_glossary_expand 802). M4 lens 2 seams: independent 3733-scope sweep new_only=[]; growth 15/15 __module__ correct, facade 61 re-exports/0 collisions, 6 import orders; carrier map no AttributeError path; comment multiset added=[] |
| 34 | D5 equivalence oracle = 74th gate script (tests/test_pipeline_equivalence.py + 11 fixtures in tests/fixtures/pipeline_equivalence/): drives run_chapter end-to-end under chat._chat/consensus.chat/save_state seams, compares full normalized trace (calls+prompt bytes, events in order, saves, console, artifacts incl report.md+findings.jsonl) against goldens captured from BASE. TYPE-AWARE scalar compare (int!=bool!=float); clock-race-safe normalization (ts/run_id/elapsed shape-asserted, never clock-equality). Gate bar amended: 74 scripts, 72 passed/2 baseline failed, 3806 checks (3739 existing + 67 oracle); existing suite counts unchanged. Anti-circularity triple-proven (implementer + 2 auditors independently re-captured all 11 from base 7844f16, sha256-identical). 3 LOW oracle limitations ACCEPTED+documented: F1 FLOAT_SUB broad decimal substitution (latent, no call rows in goldens); F2 llm_* rows below chat._chat stub not captured (bounded, chat.py not in D5 scope, call args captured); F3 chapter.py post-fix mtime = guard-probe restore (content verified equivalent). Docstring overclaims F1/F2 corrected (prose-only, inert) | gate A/B x2 72/2 3806; oracle 67/67 in-gate + from unrelated cwd + seeds 12345/987654321; orchestrator 25/25 + auditor 24/24 random-seed green; dual guard mutations red->green (VALIDATE <=->< , PATCH ==-><=); M2 type_bool red-new/green-old; M1 artifact red |
| 35 | D5 ORCHESTRATOR-CAUGHT FLAKE (fix rounds 1-2): the M1 report.md capture exposed a PRE-EXISTING production clock race — logger.py:205 run_id = strftime('%Y%m%d-%H%M%S')+command+pid is SECOND-resolution; resume scenarios call run_chapter twice in one process (same pid); same-second invocations collide -> merged tier-1 rows -> report.md header outcome/attempts order-ambiguous (crashed run1 vs translated run2). Invisible to the original 53-check oracle (no report.md capture); base has the identical race (auditor reproduced on both trees with frozen clock). NOT a D5 regression. FIX: test-side seam in drive() forces a UNIQUE pid per invocation (os.getpid -> real+counter, restored finally) -> distinct run_id even within a second -> report.md deterministically reflects the final run; applied IDENTICALLY to base capture + new compare, run_id normalized to <RUN_ID>, outcome still fully compared -> masks no D5 difference. LESSON REINFORCED (AGENTS.md): a check spanning a written artifact and a re-collection inherits the run_id clock race; assert SHAPE, force determinism, never equality-compare two independent samples of a time-derived quantity | flake reproduced intermittently under random seeds (66/1, moving between resume_chunks/resume_stage); fixed seeds green; post-fix 25/25 orchestrator + 24/24 auditor random-seed green; seam sensitivity probes still red with seam active |
| 36 | D6 commands package: 59 functions + 5 constants moved verbatim into 13 modules (12 family + lazy PEP 562 facade); entry reduced to 425 lines (bootstrap/_build_parser/resolve_project_dir/main). Accepted deviations (3 lenses signed): (1) cmd_init VERBATIM not decomposed (§5-step/§8.23 conflict resolved to §3.5 verbatim — no oracle, zero-risk); (2) FIFTH __file__ anchor review._SCRIPTS_DIR=parents[2] for cmd_review_fix's translate.py spawn (avoids importing translate.SCRIPT_DIR -> cycle F8; value==base SCRIPT_DIR); (3) 4 prose-only code-docstring fixes (config/project/store/shared) for D6-stale refs; (4) chained translate.config.DEFAULTS->config.DEFAULTS in test_glossary_count:380 (entry dropped config import; retarget to test's direct config import); (5) translate.py kept-region prose comments retained (baseline, D2-D5 precedent); (6) logs.py local _log_jsonl (D1 shared.py has only _usage_tokens, §3.5 conditional). Carve-out ended: 3 pipeline.PipelineError->errors.PipelineError, 0 residual | 60/60 bodies conform (28 byte-identical + 32 equal-after-sanctioned-rewrite + 0 genuine diffs, import-aware normalizer); constants live-equal; catch order exact byte-identical handlers; cli.md/_build_parser frozen-equal; 27/27 wirings via owning submodules (live swap fires rc99, facade swap inert rc0); cycle broken 14/14 import orders; AST 1020 scopes new_only=[] |
| 37 | D6 seam-class additions + constraint refinement: (a) CHAINED translate.<libmodule> access (test_glossary_count translate.config.DEFAULTS) is a seam class §4 missed — sweep must catch translate.<attr> where attr is a lib module the entry no longer imports; retarget to the defining module the test already imports. (b) test_parser_project 'never edited' REFINED: never alter its check logic/baseline failures, but seam-only retarget ALLOWED when its referenced cmd seam moves (same as fix_guard) — D6 edit is import addition + ns.func is translate.cmd_migrate->init_mod.cmd_migrate only, 15/20 baseline unchanged, 10c PASS. (c) D6 fix round 1 (trivial inert): REMOVED the retargeted pre-existing prose comment inside test_retry_lazy_clear case_lazy_clear:104 (AGENTS.md 'never comment an individual test'; both lenses flagged the retarget crossing added=[]); suite 5/0, only PEP 723 # lines remain, added=[] restored | orchestrator parser_project seam-only diff check; glossary_count live 72/0; retry_lazy_clear 5/0 + comment scan; net check/assert delta 0 across 21 suites (no test weakened) |
| 38 | D6 verification + audits: gate A/B x2 72 passed/2 baseline failed (74 scripts, 3806 checks — UNCHANGED from D5, seam-only migration). THREE deepest lenses, M4 first then ALL died on quota 2056 -> re-dispatched on fallback session key (conformance bg_1b4e14dd, seams bg_77cd273f, CLI bg_62b6a92a), ALL CLEAN PASS. CLI differential: TWO independent batteries (64 in-process + 66 subprocess) byte-identical exit codes/stdout/stderr/markers across CLI surface + all 8 catch-order lanes (LLMFatal->3/LLMExhausted->4 ordering proven THROUGH REAL PIPELINE deep:fatal 3/3 deep:exhausted 4/4) + happy paths + swap liveness + func identity 29/29. ONE LOW ACCEPTED baseline: migrate --dry-run stderr SyntaxWarning from FROZEN migrations/v010.py:3 prose debt, gated by bytecode-cache state (gate-cached worktree v010.cpython-312.pyc suppresses; pristine base recompiles+emits; PYTHONPYCACHEPREFIX fresh-compile makes both emit identical) — NOT a D6 regression, v010 frozen, no action (§8.21 precedent) | gen_cli_doc --check [ok]; isolation [ok] main HEAD 7fd652e; frozen+cli.md zero diff; support constants+review anchor live-equal; main_exit_codes 36/0; parser_project 15/20 baseline 10c PASS |

