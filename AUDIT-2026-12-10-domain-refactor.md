# AUDIT: Domain-Package Refactor — Verification Loop Ledger

- **Campaign:** domain-package refactor of the novel-translator skill
- **Plan:** `PLAN-2026-12-10-domain-refactor.md`
- **Spec:** `docs/superpowers/specs/2026-12-10-domain-refactor-design.md`
- **Base:** main @ 368d4e2 (plan+spec); model-split doc update b0f2891
- **Pinned goal:** see plan §0 (round-invariant; every audit tests against it + AGENTS.md)

## Model deviation (recorded)

The maintainer designated **MiniMax-M4** as the audit model from 2026-12-10
(replacing M3); workflow/AGENTS/vt-auditor references updated in commit b0f2891.
During P1 the minimax Token Plan quota was exhausted (error 2056), so by the
maintainer's explicit fallback the P1 lenses ran on the session model
**qwen4-max**. The seam-integrity lens was first dispatched on M4 (admission
succeeded, confirming the key `minimax/MiniMax-M4` + effort `on`) but failed on
quota; it was re-run on qwen4-max. D1+ audits use M4 once quota restores, else
the qwen4-max fallback. Implementation model remains Flash (also minimax; same
quota constraint applies at D1).

## P1 — static audit round (exactly one)

Five adversarial lenses fanned out in parallel on the plan @ 368d4e2:
goal-testability, goal-achievement, feasibility, convention-poisons,
seam-integrity. All read-only; no gates run (none exist pre-implementation).
Findings merged below; convergence (>=2 lenses) confirms; high-severity singles
verified against source by the orchestrator.

### Confirmed findings and dispositions

| # | Sev | Lenses | Finding (where) | Disposition / plan amendment |
|---|---|---|---|---|
| F1 | high | goal-ach, feasibility, seam | `_esc` not a duplicate: logdashboard.py:99 quote=True vs logreport.py:39 quote=False | CONFIRMED (orchestrator read both bodies). `_esc` stays domain-local; removed from consolidation inventory; logs/shared.py excludes it. Spec inventory corrected. |
| F2 | high | feasibility | D5 loop design (uniform for-each + <= guards) does not reproduce source: PATCH `==` guards + extra conditions (pipeline.py:2718/2726), CHARACTER_UPDATE `and characters_enabled` (:2831), ASSEMBLE `if failed_stage is None` (:2938), TRANSLATE no failed_stage guard, two `count_attempt=False; continue` restarts (FAITH->PATCH :2714, PATCH->VALIDATE :2806), cross-stage locals (investigation/faith_rejected/faith_errored/faith_verdict/feedback_mark :2566-2570; pending_cleanup/lines/balance_signals :2493-2495) | CONFIRMED (orchestrator read 2320-2830). D5 rewritten: chapter.py keeps the source loop VERBATIM (guards, restarts, local-init order); only stage BODIES extract to stages.py; ChapterRun carries every cross-stage local; no uniform for-each. |
| F3 | high | feasibility | main() catch order: LLMFatal/LLMExhausted subclass PipelineError (client.py:44/66); plan's PipelineError-first order collapses exit 3/4 into 2 | CONFIRMED (orchestrator read translate.py:2718-2762). D6 pins exact source order: CliError->2, LLMFatal->3, LLMExhausted->4 (retry_after_s hint), PipelineError->2, ValueError->2, LLMError->3, KeyboardInterrupt->130, OSError->2. |
| F4 | high | seam, feasibility, goal-ach | D4 rewrite omits production callers of pipeline internals: story.py:173 & tn_recheck.py:66 call swapped `_chat`; profile/review/review_notes/verify name-import `_lang_name, fill`; consensus.py:111/358 `_load_template/fill`; tn_recheck NOTES_SCHEMA/_cfg_value/background_section; story.py:190-195 | CONFIRMED (orchestrator grepped scripts+tests). §3.2 made exhaustive (functions + constants + schemas + globals); D4 rewrites EVERY `pipeline.X` access and `from lib.pipeline import` to the defining submodule; facade is re-export-only, never a call site. |
| F5 | med | goal-ach, feasibility | `_oneline` not identical: client.py:179 str()+200 cap vs characters.py:50 non-string->"" no cap | CONFIRMED (orchestrator read both). Stays domain-local; lib/text.py created only for a verified-identical pair (none confirmed); removed from required domain map and success condition 7. |
| F6 | med | goal-ach, feasibility, seam | JSONL readers differ (logdashboard._rows errors="replace" + Iterator; logreport._read_jsonl strict + Iterator; translate._log_jsonl strict + list); test_bom_tolerance covers NONE of them | CONFIRMED. read_jsonl unification conditional on verified-identical tolerance AND return type; false test-pin claim removed; D6 _log_jsonl replacement conditional; add a targeted tolerance test if unified. |
| F7 | med | goal-ach, seam | D3 omits flat/moved modules' own imports: replace.py:18 `from lib import balance`, glossary.py:37 balance, characters.py:32 glossary + :193 glossary.contextual; lib/__init__.py empty | CONFIRMED (orchestrator grep). D3 caller list adds replace.py/characters.py/glossary.py; D3 facade re-export lists specified. |
| F8 | med | feasibility | D6 commands<->translate cycle: cmd_* use CliError/_fail/SCRIPT_DIR/SKILL_ROOT kept in entry; SKILL_ROOT derived from SCRIPT_DIR | CONFIRMED. D6 relocates CliError/_fail to commands/support.py; support.py derives SKILL_ROOT/SCRIPT_DIR independently from its own __file__; translate imports commands, commands import support (no cycle). |
| F9 | med | feasibility, seam | `_gate_corpus` (pipeline.py:674) + `_GATE_CORPUS` (:671) omitted from §3.2; test_glossary_count swaps/clears them | CONFIRMED. Added to §3.2 (templates.py) and §4 seam row. |
| F10 | med | seam | §4 missing rows: run_range (test_tn_recheck:546), probe (test_ping:101), cover.requests/cover.time (test_cover:95/292/374), epub.os/subprocess/build (test_epub_build:242/345/405), client.chat via 4 chained suites (bom_tolerance/glossary_review/profile_bounds/review_notes), _chat 12th suite tn_recheck:867, SKILL_ROOT/TEMPLATES_SRC_DIR ~20 sites test_sync_config | CONFIRMED. §4 expanded with all rows; chained swaps migrated to defining submodules. |
| F11 | med | seam | `_MODEL_CACHE` pinned to core.py but only resolve_model (probe.py) reads/writes it (client.py:418/419/445) | CONFIRMED. _MODEL_CACHE -> llm/probe.py; §4 note -> llm.probe._MODEL_CACHE; suites client_cache/sdk_transport/anthropic case f. |
| F12 | med | seam, feasibility | `DASHBOARD_DIR` (logdashboard.py:61) and `_SKILL_TEMPLATES` (pipeline.py:611) are __file__ parent×3 anchors; deeper packages break them; test_log_dashboard:1465-1479 asserts __file__/DASHBOARD_DIR/source-text; §3.4 maps no constants | CONFIRMED (orchestrator read both). Constants mapped; __file__ anchors re-based to the new depth (or computed from a stable skill-root anchor); test assertions re-based. |
| F13 | med | convention, goal-test | Baseline prose-#-comment debt (~30 scripts incl config.py:60-80/consensus.py:166/client.py:24/translate.py:2731; ~11 tests incl test_client_cache.py:20) vs success condition 7 comment-clean; verbatim moves perpetuate it | CONFIRMED. Clause 7 scoped to refactor-touched code; each phase strips prose comments from moved modules (rationale -> docstrings/mirrors); pre-existing debt in untouched flat files recorded as baseline, not introduced. |
| F14 | med | goal-test | D5 "zero behavior change" not decidable from suite-green alone; no old-vs-new equivalence oracle | CONFIRMED. D5 adds a differential golden-trace equivalence check (event sequence, state transitions, budgets, prompt bytes) captured pre-decomposition and compared post. |
| F15 | med | goal-test | Clause 5 overclaims gate+smoke decide "no stale swap"; direct assignment silently creates attrs, present-but-wrong-object swap stays green | CONFIRMED. Clause 5: gate+smoke decide import resolution; stale-swap detection assigned to clause 6 seam audit. |
| F16 | med | goal-test | `python -c "import translate"` smoke non-hermetic (bare python lacks uv deps; cwd unspecified) | CONFIRMED. Replaced with `uv run` smoke / gen_cli_doc --check (already imports translate under uv); cwd specified. |
| F17 | low | convention | AGENTS.md:65-66 clock-race paragraph names logger._start_run/logdashboard.collect; not in mirror list | CONFIRMED. D1 mirror sweep adds AGENTS.md. |
| F18 | low | convention | config.local.EXAMPLES.md:183/272/374 names client.chat/consensus.chat/lib/client.py; D2 clause conditional | CONFIRMED. D2 mirror clause makes EXAMPLES.md mandatory. |
| F19 | low | convention, feasibility | §8.6 cites wrong return lines; return annotation also stale (3-tuple) | CONFIRMED. D5 fixes docstring AND annotation to the 4-tuple (outcome, state, stages_run, attempts_run); exact return lines not pinned. |
| F20 | low | goal-test | Plan adds `# noqa` to permitted constructs without amending AGENTS.md/recording deviation | CONFIRMED. §8 records # noqa as a functional tool-parsed construct (deviation from AGENTS.md literal list, consistent with its rationale; baseline uses it). |
| F21 | low | goal-test, seam | D1 "~55 swap sites" mislabel (test_log_dashboard ~40 direct calls, only logger._run_path swap); §4 _load_novel_info/_maybe_autobuild rows are calls not swaps; openai-time row wrongly cites anthropic install_openai_capture | CONFIRMED. Labels corrected: call-site retargets vs swaps; time row fixed. |
| F22 | low | seam | `client._PipelineError` alias (client.py:20) read by test_fatal_provider_errors:303 identity `pipeline.PipelineError is client._PipelineError` | CONFIRMED. Alias lands in llm/errors.py; both alias lib.errors.PipelineError so identity holds. |
| F23 | low | feasibility | v009.py:10 docstring names pipeline._escalated_cap; frozen, cannot clean | CONFIRMED as frozen cosmetic doc rot (no runtime break; v009 imports only common). Recorded deviation; not edited. |
| F25 | low | goal-ach | `_finding` not a duplicate: findings.py:113 (check,index) vs review.py:58 (entry,kind,severity,reason,**extras) | CONFIRMED. Spec inventory corrected; keep separate. |
| F26 | med | goal-ach | D3 facade re-export lists unspecified; old paths resolve via facades for non-swapped names | CONFIRMED. D3 facade lists specified; facades are re-export-only, never call sites (not shims). |

### Accepted interpretation (not a defect)

- F24 (goal-ach, low): client backends and logdashboard collect/render are split
  at MODULE level, not function level; only _run_chapter (D5) and cmd_init (D6)
  get function-level decomposition. Consistent with the user-approved spec's
  decomposition targets. No amendment.

### Refuted candidates (recorded with evidence)

- seam lens: `sched._proc` etc. are AutoBuildScheduler INSTANCE attributes
  (test_autobuild.py:113), not module swaps — no migration needed.
- seam lens: `E.epub.write_epub` (test_epub_build:202) targets the ebooklib
  singleton via epub.py:17 `from ebooklib import epub` — third-party binding,
  alias rewrite only, not a seam.
- seam lens: `profile_mod.random.sample` rides the stdlib singleton — not a seam.
- goal-testability lens: refuted its OWN suspected §4 coverage gap — every
  distinct swapped name in test_patch_flow/test_cleanup_flow/test_client_cache
  IS pinned in §4; the "~280/~55 sites" are repeated assignments/calls, not
  distinct names. (The genuine §4 gaps are the MISSING NAMES in F10, not
  under-counting of existing rows.)
- feasibility lens: v009.py:10 `pipeline._escalated_cap` is docstring prose, not
  a code import (v009 imports only `from . import common`) — no frozen-migration
  runtime break.

### Verified clean (no finding)

- All ~200 function->module line mappings in §3.2-3.5 match source exactly
  (feasibility programmatic diff, zero mismatches).
- time.sleep per-backend split correct (793/849 openai, 1037/1084 anthropic);
  e8 anthropic, client_cache/retry_policy openai.
- core.chat->retry._DEFAULT_RETRY lookup at client.py:651; 27 set_defaults sites;
  main() builds parser at call time; run_range->run_chapter local;
  logger._run_path read only inside logger.py (15 suites listed).
- No frozen migration imports a moved module (all config/project/vcs/characters).
- calibrate_speech.py:34 imports lib.findings; mock_server.py stdlib-only;
  review-e2e = README+json; no stray lib callers outside scripts/tests.
- No-migration claim holds (config DEFAULTS/templates untouched); cli.md
  byte-identity protected (gen_cli_doc reads translate._build_parser); provider
  routing untouched.

## P1 outcome

NOT a clean pass. Two high-severity design gaps (F2 D5 control flow, F3 catch
order) plus systematic seam/mapping/consolidation gaps. The plan and spec are
amended to incorporate every confirmed disposition (see plan §8 deviation table
and the amended sections). A delta-only re-audit of the structural amendments
(D5 redesign, §3.2 exhaustive mapping, §4 expansion, D6 cycle/catch-order) follows
before P2 bootstrap. No second full static round.

## Live evidence

- P1 is static; no gate exists pre-implementation. Evidence is source reads at
  368d4e2 (orchestrator verified F1/F2/F3/F4/F5/F12 bodies directly) and the five
  lens reports (task ids bg_87c34444 goal-achievement, bg_4ddb5191 convention,
  bg_84c78507 goal-testability, bg_4f17d2bb feasibility, bg_a3424726 seam).
- M4 dispatch admission succeeded (key valid); execution failed quota 2056
  (bg_4240f8cd).

## P1 delta re-audit (M4, task bg_7980f15c)

M4 quota restored; delta ran on minimax/MiniMax-M4 (effort on). CONFIRMED the major
amendments correct against source: D5 guards/init/restarts match pipeline.py:2291-3008
exactly; main() catch order byte-exact; §4 maps all 47 moving-module swap targets to
defining submodules (no facade/wrong-module rows); §3.2 maps every top-level name but
the PipelineError alias; no collect<->render cycle; frozen migrations safe (v019.py:19
is docstring prose). 8 residual findings, all dispositioned and amended:

| # | Sev | Finding | Disposition |
|---|---|---|---|
| D1 | high | autobuild._SCRIPT_PATH (autobuild.py:30) third __file__ anchor, gate-INVISIBLE (test_autobuild skips spawn) | CONFIRMED. Added to §2 anchors + §8.16 + D3 re-base; manual path verification required. |
| D2 | med | styles.STYLES_DIR (styles.py:7) fourth __file__ anchor, gate-visible | CONFIRMED. Added to anchors + D3 re-base. |
| D3 | med | D5 method omits guard read-back (stage bodies write failed_stage; guards must read run attr, not stale local) | CONFIRMED. D5 method now specifies run-attribute write/read explicitly. |
| D4 | med | test_log_dashboard case 28c scans one source; collect/render split weakens the guard | CONFIRMED. D1 requires scanning ALL dashboard sources. |
| D5 | low | §3.2 PipelineError alias (301) no explicit row | CONFIRMED. Added to __init__ row. |
| D6 | low | ledger F6 said logreport._read_jsonl strict+list (actually Iterator) | CONFIRMED. Ledger corrected. |
| D7 | low | D1 prose implies two _esc copies in collect/render | CONFIRMED. One quote=True _esc in collect.py; render calls collect._esc. |
| D8 | low | clause 7 ambiguity for import-only edits of flat remainders | CONFIRMED. Import-only rewrites don't trigger cleanup. |

Refuted / verified clean: v019.py:19, verify.py:744, test_cleanup_flow.py:3 are
docstring prose not code; no outer-loop continue/break/return inside stage bodies
(2447 break is an inner chunk loop); no nonlocal; state never rebound in loop;
ChapterRun's 9 constructor args match _run_chapter's signature; project.os/time,
R.project.atomic_write_text, migrations.chain swaps live on non-moving modules.

Delta outcome: amendments applied to plan + ledger (this commit). No second full
static round. Proceed to P2 bootstrap + D1.
