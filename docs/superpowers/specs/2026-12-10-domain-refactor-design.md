# Design: domain-package refactor of the novel-translator skill

Date: 2026-12-10
Status: design approved by the user (both sections); pre-plan.
Scope: `novel-translator/scripts/**` plus doc mirrors; tests updated in lockstep.

## Problem

The skill's code has grown into four mega-files with blurred domain boundaries
(line counts are non-empty lines):

| File | Lines | What it mixes |
|---|---|---|
| lib/pipeline.py | ~2800 | stage machine, glossary growth, chunking/token caps, targeted patching, template loading, draft state, logging glue; `_run_chapter` (line 2032) is one ~976-line function |
| translate.py | ~2473 | 30+ command implementations, the argparse tree, run-selection and log helpers |
| lib/logdashboard.py | ~1498 | data collection (`collect`, line 709), HTML rendering (`render`, line 1519), writing |
| lib/client.py | ~1076 | two wire backends (`_chat_openai` line 659, `_chat_anthropic` line 918), retry ladder, JSON extraction |

Helpers are duplicated across modules (`_esc`, `_usage_tokens`, three JSONL
readers, `_oneline`, `_finding`, ...). Finding "where does X live" means
reading whole mega-files.

## Pinned goal (round-invariant)

Reorganize the code into one package per multi-module domain, consolidate
exact-duplicate helpers, and decompose the monolith functions, with **zero
behavior change**:

1. CLI surface byte-identical: `references/cli.md` regenerates to the
   committed bytes; exit codes and console markers (`[ok]`/`[warn]`/`[FAIL]`,
   `[CHAPTER_NNNN]`, `retry_after_s=N`) unchanged.
2. Project data shapes unchanged; no new migration; `scripts/migrations/`
   frozen; `assets/templates/` untouched.
3. Stage order, state transitions, retry/patch budgets, log-event shapes, and
   deterministic chunk packing preserved.
4. `uv run tests/run_all.py` green in every phase's isolated checkout, re-run
   to rule out clock races.
5. No compatibility shims: old module paths disappear; every caller,
   including tests, moves to the new ones.
6. Repo conventions hold: docstrings only (no prose comments), doc mirrors
   updated in the same phase, verification loop per AGENTS.md.

Success condition: the domain map below is realized on main through
fast-forward-merged, live-verified, audited phases; the final gate is green on
repeated runs; no stale module reference remains in code or docs.

## Constraints discovered (evidence)

- Tests stub via module-attribute swaps (`setattr(module, name, fake)` with
  orig/restore in try/finally). Cross-module calls must keep the
  `from lib import X; X.f(...)` module-object style so a swap lands regardless
  of where `f` is defined. Name-imports (`from lib.X import f`) across module
  boundaries break the seam and are banned.
- `gen_cli_doc.py` reads `translate._build_parser()` live;
  `tests/test_cli_doc.py` byte-compares the regenerated doc and swaps
  `translate._build_parser`. The parser therefore stays in `translate.py`.
- `main()` dispatches via `args.func(args, project_dir)` (argparse
  set_defaults), so command functions can move freely if parser wiring
  imports them from their new home.
- `tests/run_all.py` runs each suite as a fresh subprocess, parses its
  summary line, and fails zero-check suites (vacuous-green guard).
- Nothing outside `scripts/` and `tests/` imports these modules.
- `.gitignore` excludes any directory named `export/` (build artifacts), so
  the ebook domain package is `lib/ebook/`, not `lib/export/`.
- AGENTS.md: no prose comments in scripts or tests (integration suites keep a
  suite-level docstring); doc mirrors are normative; non-trivial changes go
  through `workflows/verification-loop.md` (worktree isolation, live gates,
  adversarial audit, ff merge; vt-implementer on Flash, vt-auditor on
  MiniMax-M3 with the model passed explicitly at dispatch).

## Target architecture

```
scripts/
  translate.py            # thin entry: stream bootstrap, _build_parser, main(),
                          # resolve_project_dir, CliError/_fail
  gen_cli_doc.py          # unchanged contract (reads translate._build_parser)
  calibrate_speech.py     # import line follows the findings move; behavior unchanged
  lib/
    config.py             # flat - already its own domain
    project.py            # flat - chapters, manifest, frontmatter, completeness
    errors.py             # flat - PipelineError
    characters.py         # flat - frozen migration v021 imports lib.characters
    text.py               # OPTIONAL: only if a verified-identical helper pair exists
    commands/             # CLI implementations, one module per command family
      init.py             #   init, seed, migrate, sync, sync-config
      run.py              #   translate, retry, mark
      glossary.py         #   glossary + nested actions + cascade-verify glue
      review.py           #   review, review fix, review notes
      verify.py           #   verify
      notes.py            #   tn, recap
      voice.py            #   profile, styles
      status.py           #   status, completeness/ignored-chapter reporting
      logs.py             #   logs + run-selection helpers
      build.py            #   build-epub
      maintenance.py      #   util replace, ping
      support.py          #   _run_start/_run_end, config loaders, autobuild
                          #   trigger, shared confirm
    pipeline/
      __init__.py         # facade: run_chapter, run_range, parse_range, STAGES
      chapter.py          # stage loop, resume, retry/patch budgets
      context.py          # ChapterRun: the per-chapter state + logging methods
      stages.py           # one function per stage: TRANSLATE ... ASSEMBLE
      chat.py             # _chat: the consensus wrapper (the test injection seam)
      util.py             # _cfg_value, _is_count, parse_range + entry helpers
      state.py            # draft state load/save, STATE_VERSION
      templates.py        # fill, loading/revisions, background/neighbor/feedback
      chunking.py         # token caps, packing, escalation, response-cut
      patching.py         # target selection, windows, rendering, validation
      growth.py           # glossary expand/context/cleanup, overbind, declines
      schemas.py          # TRANSLATION_SCHEMA, TERMS_SCHEMA, ...
      events.py           # chapter start/end logging glue
    llm/
      __init__.py         # facade: chat, probe, resolve_model, errors, extract_json
      core.py             # chat dispatch, _resolve_cap, auth/url helpers
      retry.py            # retry ladder, wait policy, fatal-code classification
      openai_backend.py   # OpenAI-compatible backend (named to avoid SDK shadowing)
      anthropic_backend.py # Anthropic backend + usage normalization
      probe.py            # probe, resolve_model
      extract.py          # JSON extraction, fence/span handling
      errors.py           # LLMError, LLMFatal, LLMExhausted
      consensus.py        # fan-out/merge (from lib/consensus.py)
    glossary/             # store.py (today's glossary.py), balance.py, verify.py
    review/               # glossary.py (today's review.py), notes.py, fix.py,
                          # findings.py
    notes/                # tn.py, recheck.py (today's tn_recheck.py)
    story/                # recap.py (today's story.py), profile.py, styles.py
    ebook/                # epub.py, cover.py, assemble.py, autobuild.py
    logs/
      logger.py           # event writing, run lifecycle
      report.py           # today's logreport.py
      shared.py           # NEW: _usage_tokens, conditional JSONL reading (_esc domain-local)
      dashboard/          # collect.py (data) + render.py (HTML) + write facade
    replace.py            # flat - maintenance text replacement
    vcs.py                # flat
    migrations/           # FROZEN - not touched
```

Facade rule: each package's `__init__.py` re-exports the domain's public
names for import convenience; a facade is the domain's API, not a shim for
an old path. Production call sites import the DEFINING submodule as an
object and call through it (`from lib.glossary import store; store.search(...)`),
never the facade and never a name-import. The swap seam for every name is
therefore its defining submodule, and tests swap that same object. This
keeps every attribute swap live regardless of where a function moves.

Commands live under `lib/` so every module shares one import root
(`scripts/` on sys.path); `translate.py` remains the only entry script.

Flat remainders (config, project, errors, replace, vcs) each already are
their domain; packaging a single cohesive module would be ceremony.
characters.py also stays flat: frozen migration v021 imports lib.characters,
so moving it would break a migration that must not be edited.

## Decomposition targets

1. **pipeline `_run_chapter`** (pipeline.py:2032-3008) -> `chapter.py` keeps
   the resume/retry loop and shared failure tail; each
   `start_idx <= _STAGE_IDX[...]` block becomes one stage function in
   `stages.py`; the `stage_enter/stage_exit/advance/log_gate` closures become
   an explicit per-chapter run context. Acceptance: identical event order and
   state transitions under the pinning suites (test_patch_flow,
   test_pipeline_log_events, test_retry_feedback, test_overbind_autofix,
   test_cleanup_flow, test_characters_flow, test_chunking,
   test_token_cap_ceiling, test_neighbor_context, test_retry_policy,
   test_fatal_provider_errors, test_status_degrade).
2. **client.py** -> `llm/openai.py`, `llm/anthropic.py`, `llm/retry.py`,
   `llm/extract.py`; the facade keeps chat/probe/resolve_model and the error
   classes. Acceptance: test_anthropic_backend, test_sdk_transport,
   test_client_cache, test_retry_policy, test_fatal_provider_errors,
   test_ping green with swap targets moved.
3. **logdashboard.py** -> `logs/dashboard/collect.py` + `render.py` + write
   facade; `logs/shared.py` dedupes `_usage_tokens`/JSONL reading (conditional); `_esc` stays domain-local
   with logreport. Acceptance: test_log_dashboard (heavy attribute-swap coverage) and the
   dashboard shape checks green.
4. **translate.py** -> `lib/commands/*` per family; `cmd_init`
   (translate.py:279-513) decomposed into step functions; the ~450-line
   glossary cluster becomes per-action functions; the entry keeps bootstrap,
   parser, main, resolve_project_dir, CliError (~450 lines). Acceptance:
   test_cli_doc byte-identity, test_command_defaults, test_main_exit_codes,
   test_parser_project green with references moved.

## Consolidation inventory

Confirmed identical (consolidate):

| Helper | Sites | Target |
|---|---|---|
| `_usage_tokens` | logdashboard.py:145, logreport.py:97 | logs/shared.py (verified identical) |

Verified NOT duplicates (keep domain-local — P1 audit evidence):

| Helper | Sites | Why separate |
|---|---|---|
| `_esc` | logdashboard.py:99 (quote=True), logreport.py:39 (quote=False) | different HTML escaping; merging changes dashboard attributes or report cells |
| `_oneline` | client.py:179 (str()+200 cap), characters.py:50 (non-string->"", no cap) | different coercion/truncation; lib/text.py is OPTIONAL, created only if a verified-identical pair exists |
| `_finding` | findings.py:113 (check,index), review.py:58 (entry,kind,severity,reason,**extras) | unrelated signatures/schemas |
| JSONL readers | logdashboard._rows:77 (errors="replace", Iterator), logreport._read_jsonl:50 (strict, Iterator), translate._log_jsonl:2459 (strict, list) | differ in tolerance AND return type; unify only a verified-identical subset; NO run_all suite pins them (test_bom_tolerance covers none) — add a targeted test if unified |

Case-by-case (consolidate only if semantics are identical; otherwise keep
domain-local):

- `_strip_fences` (client.py:1140) vs `_strip_fence` (logdashboard.py:339)
- `contextual`: characters.py:174 DELEGATES to glossary.py:532 (a caller, not a duplicate)
- `_model_findings`: review.py:161 vs review_notes.py:211; report scaffolding
  review.write_report vs review_notes.write_report

Frozen: migration helpers (`_blocks`/`_one_block`/`_as_int` across
v013-v021). Future migrations use migrations/common.py.

Rule: **behavior preservation outranks DRY.** The plan verifies each
candidate pair's semantics before consolidating; any difference keeps them
separate.

## Phasing

Each phase is one verification-loop cycle: implement once in an isolated
worktree -> live gates (>=2 runs) -> adversarial audit of the executed code
against the pinned goal -> ff merge -> remove checkout.
`python workflows/check_isolation.py --verify` at every boundary. Doc mirrors
update inside the phase that moves the code.

- **P1 logs + shared**: logger/report/dashboard split, logs/shared.py,
  optional lib/text.py (only if a verified-identical pair exists). Establishes the package pattern; lowest risk.
- **P2 llm**: client split + consensus move.
- **P3 domain moves**: glossary/, review/, notes/, story/, ebook/ packages;
  all callers (pipeline, translate, tests) follow.
- **P4 pipeline leaves**: templates, chunking, patching, state, schemas,
  events extracted; `_run_chapter` still whole, calling the new modules.
- **P5 pipeline core**: growth.py extraction + `_run_chapter` decomposition.
  The behavior-risk peak gets its own phase and the deepest audit.
- **P6 commands**: lib/commands/ + thin translate.py; cli.md byte-check;
  final full-gate re-runs and doc sweep.

Ordering rationale: domains reach their final paths (P3) before pipeline
extraction (P4/P5) imports them, and commands (P6) wire to final locations
once, so no phase rewrites another's import fixes.

## Verification protocol (per phase)

- Gate: `uv run <worktree>/tests/run_all.py` by absolute path, at least twice;
  a single green is not evidence (AGENTS.md clock-race rule). Vacuous-green
  probe once per new checkout shape.
- Isolation: check_isolation.py --verify at phase boundaries; contamination
  fails the phase.
- Roles: vt-implementer (Flash) implements; vt-auditor (MiniMax-M3) audits -
  the model argument passed explicitly on every audit dispatch.
- Audit lenses: goal-testability; seam integrity (every moved swap target
  resolves and still exercises the intended code - no test silently
  retargeted); behavior preservation (event order, state transitions,
  budgets, packing determinism); convention compliance (no prose comments,
  domain docstrings present, doc mirrors current); CLI byte-identity.
- Merge: fast-forward only after green gates and audit dispositions applied.

## Doc mirrors

- references/file-formats.md: module path references (config.py stays;
  pipeline/client/dashboard paths change).
- SKILL.md / README.md: module mentions and maintenance-workflow restatements.
- references/maintenance.md, references/ingestion.md: path/behavior mentions
  as touched.
- references/cli.md: must NOT change (parser identical); test_cli_doc enforces.
- Plan/audit artifacts follow repo convention:
  PLAN-2026-12-10-domain-refactor.md at root, archived on completion.

## Risks

- Stage decomposition (P5) is the behavior-risk peak: own phase, event-order
  assertions, deepest audit.
- Import churn hiding a missed caller: per-phase grep sweep for old paths;
  gates catch most; audit lens checks the rest.
- Test seam drift (a swap landing on a facade re-export instead of the
  lookup site): seam-integrity lens; swap where the name is looked up at
  call time.
- Clock-race greens: repeated gate runs.
- Doc drift: per-phase mirror sweep and a final re-read.

## Out of scope

- CLI surface changes, project data-shape changes, new migrations.
- Editing shipped templates/assets.
- Migration code (frozen).
- Root-level repo tidying (plan/audit artifacts, example/);
  calibrate_speech.py and gen_cli_doc.py internals beyond their contracts.
- Performance work or provider-routing changes (quality-over-quota rule
  untouched).

## Decisions

- 2026-12-10: user chose "Full internal reshape" (no shims, tests in lockstep)
  and the "Domain packages" layout; architecture and execution design
  approved section by section.
