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

D3 (2026-12-10 ~19:05 CET): quota exhausted AGAIN (2056). Both M4 audit lenses
failed mid-work — seams bg_8a5bfd52 (had confirmed the staged surface and pulled
the production diff) and conformance bg_6088f95f (had extracted the base tree to
temp and run the AST comparison). First fallback attempt (bg_c44e439d/bg_166b7f12,
model omitted) ALSO died on 2056 within ~70s: ROOT CAUSE — vt-auditor/agent.md
frontmatter pins model: minimax/MiniMax-M4 (effort: max), so omitting the model
argument inherits the AGENT-PINNED M4, not the session model. The P1-era note
"fall back by omitting model" is wrong for this agent config. Corrected fallback:
explicit provider/model key. Bare "qwen4-max" is REJECTED by task-model-override
(must use provider/model syntax). Discovered via session_get("me"): the session
model key is **custom_provider:alibaba-token-plan/qwen4-max** (variant thinking,
effort xhigh) — a DIFFERENT token plan from MiniMax's, which is why the root
session keeps working while minimax children hit 2056. Naming the parent session
model keeps inherited effort; omit effort. D3 audits re-dispatched on that key:
seams bg_52ff1e5c, conformance bg_a0329d42 (admitted). USE THIS KEY for any
further quota fallback (audits AND implementer — Flash is minimax too). M4
remains the designated audit model; the fallback is a temporary quota workaround,
not a policy change.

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

## D1 dynamic round — gate evidence

- Implementer: vt-implementer (Flash), task bg_88ce8f3c. Isolation verified clean
  before/after (main HEAD 7fd652e, source uncontaminated).
- Gate run 1 (checkout, bg_3812044a): **71 passed, 2 failed (73 scripts, 3739
  checks)**. Failures: test_fix_guard.py (10e/10f), test_parser_project.py (~20).
- Baseline confirmation (orchestrator ran BOTH failing suites on the BASE main
  tree @ 7fd652e, pre-D1): test_fix_guard 98 passed/2 failed (10e/10f);
  test_parser_project fails identically (1a-10b path-resolution checks). Root
  cause: Windows temp short-path — tests expect R:\Temp\nt-* but argparse/
  subprocess resolve C:\PROGRA~3\Temp\nt-*. Environmental, pre-existing, NOT
  introduced by D1. D1 touched only logger/logreport/logdashboard imports in
  translate.py, not the parser or fix.py.
- All D1-relevant suites PASS: test_log_dashboard, test_logger, test_log_report,
  test_log_routing, test_logs_cli (plus test_patch_flow, test_pipeline_log_events,
  test_consensus, test_characters_flow, test_cleanup_flow, etc.).
- Disposition: D1 introduces ZERO new failures. Success condition 1 amended to
  "no new failures vs base" with these documented baseline exclusions (§8.24).
- Implementer deviations (accepted, evidence-backed): read_jsonl NOT unified (no
  matching tolerance+return-type pair); _esc one quote=True copy in collect.py,
  render calls collect._esc, report keeps quote=False; _strip_fence/contextual/
  _oneline kept separate; text.py NOT created; _SHAPE_REGISTRY placed in collect.py
  beside _parse_body; brief's caller list overstated (verify/story/tn_recheck/
  review have no logs refs — grep-verified, correctly untouched); SKILL/README/
  maintenance need no edits (no logs mentions); deletion via mavis-trash
  (Remove-Item blocked by safety policy). Self-checks: py_compile 28 files exit 0,
  import smoke exit 0, DASHBOARD_DIR resolves to assets/dashboard, no circular
  imports. No gates run by implementer; no commit by implementer.
- Gate run 2 (bg_ed0fc505): IDENTICAL 71 passed / 2 failed (test_fix_guard 98/2,
  test_parser_project 15/20). Stability confirmed (x2 rule); deterministic
  baseline reds, zero new failures from D1.
- Seams+conventions audit (M4, bg_4fbbd1dd): CLEAN pass. Every _run_path swap live
  on the logs.logger defining object (17 suites); dashboard case 28c scans all
  three module sources; moved modules behavior-identical to base (logger 422->421
  lines, only the _LLM_IO_EVENTS prose comment relocated into log_event's
  docstring; report 356->346, _usage_tokens to shared; all 68 dashboard names
  survive across collect/render/__init__, DASHBOARD_DIR parent x3 -> x5); no prose
  comments or shims introduced; AGENTS.md + file-formats.md mirrors updated,
  cli.md unchanged. TWO LOW findings, both cosmetic, orchestrator-fixed in checkout:
  (a) assets/dashboard/report.js:6 stale "logdashboard" comment (asset dir not in
  frozen set) -> updated to logs/dashboard/collect.py; (b) pipeline.py:1991-1993
  continuation over-indent after logreport->report rename -> alignment corrected.
- Conformance+correctness audit (M4, bg_3b8978c7): CLEAN pass, no med/high.
  Evidence: AST name-inventory dropped-set EMPTY (all 68 dashboard names + constants
  landed, AST-identical values); bodies prefix-only rewrites; live differential
  exec'ing base logdashboard vs new modules -> collect() dicts EQUAL and render()
  HTML BYTE-IDENTICAL (33,924 bytes seeded / 32,486 degraded); DASHBOARD_DIR parent x5
  resolves to same assets/dashboard; _esc quote=True one copy in collect, render
  calls collect._esc, report quote=False; read_jsonl correctly not unified; zero
  unresolved globals / dead imports / prose comments; every caller moved, no facade
  call sites; mirrors updated, cli.md unchanged, no migrations/templates/config touched.
  FOUR LOW: (a) report.js:6 stale comment — already fixed; (b) untracked lib/logs/
  landing hazard — handled by git add -A at commit; (c) cli.md --check not live-verified
  by auditor — orchestrator ran gen_cli_doc.py --check (see below); (d) benign eager
  facade import coupling (lib.logs.logger transitively imports lib.project/PyYAML) —
  accepted, no cycle, all callers already import project.
- D1 disposition: CLEAN. No new gate failures (x2 stable 71/2 baseline). Both audits
  pass. Cosmetic fixes applied. D1 committed on scratch/domain-refactor; merge deferred
  to campaign end (P4 after D6 + Dn whole-branch audit).

## D2 dynamic round — gate evidence and fix loop

- Implementer: vt-implementer (Flash), task bg_c95bee03. Created lib/llm/ (9 modules:
  __init__, errors, retry, core, openai_backend, anthropic_backend, probe, extract,
  consensus); deleted lib/client.py + lib/consensus.py (mavis-trash, recoverable);
  migrated 8 production callers + 22 seam suites + 3 docstring-only suites; mirrors:
  file-formats.md (5 sites) + config.local.EXAMPLES.md (6 sites); docstring-only flat
  edits: config.py, errors.py. SKILL/README/maintenance/ingestion/AGENTS scanned — no
  module-path mentions, no edits needed.
- Implementer deviations (audit sign-off pending): (1) MATERIAL — facade probe()
  function re-export shadows the llm.probe submodule attribute (empirically verified:
  "from lib.llm import probe" binds the function, breaking defining-submodule imports);
  omitted the probe re-export, kept resolve_model, documented in the facade docstring;
  seam rule + pinned goal outrank the plan §3.3 convenience facade list. (2)
  config.local.json copy moot (absent in both trees, orchestrator-verified). (3)
  config.py: docstrings + one stale comment text (line 77) updated; no logic change.
  (4) errors.py docstrings updated (flat, docstring-only). (5) constants unassigned in
  §3.3 placed: _CHAT_TIMEOUT/_THINK_BLOCK_RE/_GUIDED_UNSUPPORTED_RE -> core.py;
  _MODELS_TIMEOUT -> probe.py; _PAIRS/_FENCE_RE -> extract.py (single definitions,
  call-time module-object reads). (6) probe.resolve_model default arg is the literal
  "openai" (= core._OPENAI_PROTOCOL value) to avoid an import-time cross-module read
  under the core<->backend cycle. (7) consensus local list errors -> errors_list
  (module shadowing; behavior-neutral). (8) two check labels renamed (consensus f1,
  verify i5); counts unchanged. (9) moved-module prose comments stripped, rationale
  relocated to docstrings (_DEFAULT_RETRY -> retry module docstring; consensus comments
  -> _trace_hook/chat docstrings).
- Orchestrator pre-gate checks: isolation [ok] exit 0 (main HEAD 7fd652e); scope = 39
  tracked files + untracked llm/ exactly as reported (migrations/assets/cli.md/
  test_fix_guard/test_parser_project untouched); gen_cli_doc.py --check [ok] exit 0;
  _MODEL_CACHE defined only at llm/probe.py:21, all test refs via llm_probe;
  LLMError/LLMFatal/LLMExhausted defined once in llm/errors.py with
  "from lib.errors import PipelineError as _PipelineError"; identity assertion
  retargeted at test_fatal_provider_errors:305; main() catch order byte-preserved with
  only the pinned client.* -> llm_errors.* renames (LLMExhausted comment kept).
- Mutation probe (orchestrator): test_retry_policy run() swap "openai_backend.time =
  log" -> "= SleepLog()" (wrong object, same class — avoids real backoff sleeps):
  30 passed / 1 failed, exactly "2 the wait is the provider's hint" red; restored ->
  31/0 exit 0. The per-backend time seam is live on llm.openai_backend.time and the
  sleep assertions are non-vacuous.
- Gate pre-fix run 1 (bg_d2d3ec3e): 70 passed / 3 failed, 3738 checks. NEW failure:
  test_anthropic_backend e1 (think-strip). Root cause: moved constant corrupted during
  the implementer's file write — core.py:31 had
  _THINK_BLOCK_RE = re.compile(r"^\s*`think`.*?`/think`\s*", re.DOTALL)
  vs base r"^\s*<think>.*?</think>\s*" (angle brackets became backticks). The strip
  silently no-opped on BOTH backends (the openai path has no suite assertion covering
  it; anthropic e1 caught it). Fix attempt 1 (orchestrator): restored the base regex
  byte-for-byte; anthropic suite 36/0 exit 0. Constant sweep: _FENCE_RE (extract.py:12)
  and _GUIDED_UNSUPPORTED_RE byte-identical to base; consensus.py has no re.compile;
  no other backtick corruption in code lines (remaining backticks are docstring prose
  and the legitimate _FENCE_RE).
- Check-count deficit (3739 -> 3738): NOT a dropped check() call — base and current
  anthropic sources both carry 37 calls and both execute 36 (one conditional). Post-fix
  dual-tree comparison of all 24 touched suites (bg_c5a3af76): identical executed check
  counts, zero failures in both trees -> the -1 was a downstream symptom of the regex
  corruption (a conditional/loop check elsewhere executed one fewer time), resolved by
  the fix.
- Gate post-fix run A (bg_cf785126): 71 passed / 2 failed (73 scripts, 3739 checks) —
  identical to the D1 baseline; only the environmental reds test_fix_guard (10e/10f)
  and test_parser_project (~20 path-resolution checks).
- Gate post-fix run B (bg_80c546c5): IDENTICAL 71 passed / 2 failed (73 scripts,
  3739 checks). Stability confirmed (x2 rule); zero new failures from D2 post-fix.
- D2 audits dispatched (M4, effort on): seams+conventions bg_66917a00,
  conformance+correctness bg_fc6ffa1b (all-constant byte comparison per the corruption
  lesson + live differential on both protocols).
- Seams+conventions audit (M4, bg_66917a00): CLEAN at the seam layer — no high/medium.
  Evidence: all 44 swap sites target names defined on the swapped module object; every
  §4 client/consensus row resolves on its pinned defining submodule at call time and the
  swapping suite swaps that same object (full table in task output); per-suite time
  mapping verified case-by-case (client_cache cases 4/5/6/8 all drive the openai ladder;
  cases 1-3 no sleep path); sdk_transport proxies forward every SDK attribute and
  override only OpenAI()/Anthropic(); facade never a call site (20 production import
  lines all bind submodule objects); main() catch order byte-exact at translate.py:2723-2767
  incl the preserved LLMExhausted comment; llm/* has exactly one permitted # line
  (retry.py:108 type: ignore); frozen paths/cli.md/test_fix_guard/test_parser_project
  untouched; no shims (lib/__init__.py empty, old files deleted). EXTRA: bidirectional
  docstring-stripped code-line comparison base vs package found ZERO added executable
  logic (only errors_list rename, default-arg literal, stripped comment tails); restored
  _THINK_BLOCK_RE byte-identical to base; retry_lazy_clear preload retarget a no-op in
  both directions (pipeline already imported client transitively at base).
  DEVIATION #1 RULED: **ACCEPT** — reproduced empirically in a temp synthetic package:
  re-exporting probe() binds the function and breaks translate.py:677/688 ping path AND
  test_ping swaps; nothing needs the facade function; the collision is unique to probe.
  Plan §3.3 facade list to be amended (probe omitted, reason recorded).
  THREE LOW findings: (a) 13 test docstrings/labels name the nonexistent dotted path
  "llm.llm_consensus.chat" (test_verify 204/231/232/234/444/1069/1075, test_verify_cascade
  26/138/715, test_overbind_autofix 27/188, test_patch_flow 6, test_regen_commands 13) —
  D2-introduced prose defect, assertion bodies unchanged; orchestrator one-line sweep
  before commit. (b) config.local.EXAMPLES.md:336 claims ".get()" where code uses getattr
  — PRE-EXISTING inaccuracy D2 merely re-pointed; fix the word in the same mirror edit,
  recorded as incidental baseline doc fix. (c) ledger-location gap: checkout AUDIT ends
  at P1 delta; D1/D2 sections live in the main tree's uncommitted copy (sanctioned by
  check_isolation.py's own scope docstring) — resolved at P4 by the final docs commit
  after the ff merge.
- Conformance+correctness audit (M4, bg_fc6ffa1b): CLEAN pass — behaviour-preserving,
  no high/medium. Evidence: AST inventory dropped=[] / plan_mismatch=[] / new_names=[];
  every §3.3 name landed once in its pinned file; ALL constants live-verified equal
  (pattern+flags for the three regexes incl the restored _THINK_BLOCK_RE, timeouts,
  _DEFAULT_RETRY, ZAI_FATAL_CODES, _PAIRS, protocol strings); body diffs only docstring
  prose + the two documented deviations; time/SDK bindings per backend (sleeps 2+2,
  retry/core/probe/consensus import no time); call-time dispatch confirmed live; exception
  bases/sibling/identity live-verified; catch order byte-preserved; cycle safety: zero
  import-time cross-module attribute reads, fresh-process import probe of all 9 modules
  + pipeline/verify/story/translate OK with real SDKs (openai 2.24.0/anthropic 0.87.0),
  post-import mutable state untouched; LIVE DIFFERENTIAL: 24 scenarios byte-identical
  (diff_count 0) — 429 ladders incl recorded sleeps [5,30,120] and retry_after_s/reset_at,
  fatal 400 code 1214, HTTP-200 fatal payload, think-strip BOTH backends, empty-content
  diagnostics, guided fallback BOTH protocols, hint-beyond-cap, connection ladders, 404,
  usage flattening + max_tokens_limit, no-key Omit, anthropic usage normalization, probe()
  12 sub-cases, pure helpers (_resolve_cap matrix/_wait_seconds/_retry_after_seconds/
  _fatal_code/extract_json), resolve_model caching, consensus single/two-block merge/
  mixed-failure preference/arbitration — identical call shapes, log_event payloads, stdout.
  Hygiene: no prose #, no dead imports, no unresolved globals, zero residual lib.client/
  lib.consensus refs, zero facade name-imports in production. Frozen migrations' stale
  docstrings deliberately untouched (§8.21 precedent). TWO LOW, convergent with the seams
  lens: the .get()/getattr mirror inaccuracy (pre-existing) and the 14 doubled-prefix
  llm.llm_consensus.chat prose strings.
- D2 dispositions: both audits CLEAN. Orchestrator cosmetic fixes applied in checkout:
  (a) 14 prose strings llm.llm_consensus.chat -> llm.consensus.chat across 5 suites
  (overbind 2, patch_flow 1, regen 1, verify 7, verify_cascade 3); (b) EXAMPLES.md
  ".get()" -> "getattr" (incidental baseline doc fix). Post-sweep re-run of the 5 suites:
  42/286/8/111/96 passed, 0 failed, exit 0 each. Ledger-location gap (seams low c)
  resolved at P4 by the final docs commit after the ff merge. Plan amended: §3.3 facade
  list (probe omitted) + constant placements; §8.25-8.28 recorded.
- D2 disposition: CLEAN. Gate x2 post-fix stable 71/2 3739 (baseline only). Fix loop
  closed at attempt 1/5. D2 COMMITTED on scratch/domain-refactor: 3951a73 (47 files,
  +1910/-1767; client.py/consensus.py deleted, llm/ 9 files created). Isolation verified
  clean after commit (main HEAD 7fd652e). Merge deferred to campaign end (P4).

## D3 dynamic round — gate evidence and deviations

- Implementer: vt-implementer (Flash), task bg_80927b32. 16 whole-file moves into 5 new
  packages (glossary: store/balance/verify; review: glossary/notes/fix/findings; notes:
  tn/recheck; story: recap/profile/styles; ebook: epub/cover/assemble/autobuild) + 5
  facades; 16 old files deleted (mavis-trash); 41 files modified (translate import block
  + 1 docstring, calibrate_speech findings split, pipeline :63 split + 2 function-local
  verify imports, replace/characters import-only, file-formats.md 2 sites, 35 test
  suites). Changes staged (git add -A), NOT committed. 62 files, +467/-164 under -M
  rename detection; all 16 moves detected as renames.
- Implementer deviations (audit sign-off pending):
  (1) STRUCTURAL — facades re-export LAZILY (PEP 562 __getattr__) instead of D1/D2-style
  eager imports. Claim: eager facades provably break import translate — verify.py:87,
  review.py:20, review_notes.py:40, profile.py:12 name-bind fill/_lang_name from
  lib.pipeline at module level; pipeline.py:63's own imports reach those bindings while
  pipeline is partially initialized -> ImportError (mechanism reproduced empirically in
  a temp synthetic package). §3.6 re-export NAME LISTS preserved exactly; facades never
  call sites; package init side-effect-free; each facade docstring documents its cycle.
  D4 will later rewrite the fill/_lang_name name-bindings (pipeline.templates).
  (2) Brief map correction: fix.py had a RELATIVE import "from . import balance,
  glossary, review" (fix.py:37) the orchestrator's ^from-lib grep missed; implementer's
  sweep caught it; rewritten to absolute defining-submodule imports.
  (3) Local-name aliasing: translate/pipeline/tests keep base local names via
  "store as glossary", "glossary as review", "notes as review_notes", "recap as story",
  "recheck as tn_recheck" — aliases bind the DEFINING submodule objects; usage-site text
  unchanged except pinned sites (characters.py:193, epub chained swaps).
  (4) Minor docstring hygiene + one factual fix: story/recap.py docstring named
  tn_recheck.default_chat (nonexistent) -> notes.recheck.make_chat (verified vs
  tn_recheck.py:58).
  (5) Frozen doc rot left per §8.21: migrations v018.py:3 / v019.py:3,37 name lib/verify.py.
- Dedup verdicts (all KEEP SEPARATE, evidence in task output): _finding (F25, different
  signatures/shapes); _model_findings (different markers/templates/jobs/schemas/row
  handling/output shapes); write_report (different signatures/frontmatter/body).
- Facade collisions: only assemble.assemble (ebook) — omitted + documented per §8.25
  precedent; all other re-export names checked against submodule names (glossary 22,
  review 21, notes 5, story 10, ebook 7): no further collisions; "from lib.ebook import
  assemble" verified to bind the module.
- Orchestrator pre-gate checks: isolation [ok] exit 0 (main HEAD 7fd652e); frozen paths
  + llm/ + logs/ + cli.md ZERO diff vs 3951a73; staged 62 files +467/-164, unstaged
  empty; gen_cli_doc.py --check [ok] exit 0; calibrate_speech.py --help exit 0 (success
  clause 4); anchors live-verified: ebook.autobuild._SCRIPT_PATH =
  <wt>/novel-translator/scripts/translate.py (gate-invisible anchor, parent x2->x3),
  story.styles.STYLES_DIR = <wt>/novel-translator/assets/styles (parent x3->x4).
- Implementer self-checks: constant AST byte-comparison vs 3951a73 — 14/16 modules fully
  identical incl all 25 regexes; only diffs are the 2 intended anchor re-bases (D2
  corruption lesson applied); copies hash-verified byte-identical before editing;
  py_compile 99 files OK; import smoke 4 in-process orders + 17 fresh-process imports OK;
  zero residual old-path references (sweeps incl relative imports, dynamic imports,
  dotted strings).
- Mutation probe (orchestrator): test_bom_tolerance case_7 swap "styles.STYLES_DIR =
  presets" -> "profile.STYLES_DIR = presets" (wrong object; profile has no STYLES_DIR,
  setattr creates it): 31 passed/2 failed — exactly 7a/7b red (production listed the
  real shipped presets classic/literary/modern/transmigration instead of the temp
  fixture); restored -> 33/0 exit 0. The story.styles seam is live and the re-based
  anchor is exercised.
- Gate run 1 (bg_eace5da7): 71 passed / 2 failed (73 scripts, 3739 checks) — identical
  to D1/D2 baseline; only test_fix_guard (10e/10f) + test_parser_project environmental
  reds. Zero new failures, zero lost checks.
- Gate run 2 (bg_7eb99ecc): IDENTICAL 71/2 3739. Stability confirmed (x2 rule).
- D3 audits first dispatched (M4, effort on): seams+conventions bg_8a5bfd52,
  conformance+correctness bg_6088f95f — BOTH FAILED on quota (2056) mid-work; no
  verdicts produced. Re-dispatched on qwen4-max per the recorded maintainer fallback
  (see Model deviation section): seams+conventions and conformance+correctness, same
  briefs (lazy-facade ruling, alias audit, independent all-constant re-comparison per
  the D2 lesson, live differentials). Admitted on the session-model key; results below.
- Seams+conventions audit (qwen4-max fallback, bg_52ff1e5c): CLEAN pass, no high/medium.
  Evidence: 171/0 live identity probe (every alias IS its defining submodule, no alias
  binds a facade; all 65 facade re-exports return the identical submodule object; unknown
  names AttributeError; package inits side-effect-free; 7 import orders); every D3 §4 seam
  verified call-time on the pinned object with the suite swapping that same object
  (command_defaults/fix_guard/bom_tolerance/autobuild/cover/epub_build incl the 12 chained
  E.build retargets and the ebooklib non-seam); AST scan: no swapped-name default-arg
  capture; zero check( lines added/removed in the 62-file diff; frozen paths/cli.md zero
  diff; translate.py exactly 2 hunks (imports + cmd_verify docstring); comment rationale
  relocated verbatim; dedup verdicts honest (signatures/templates/frontmatter differ).
  DEVIATION 1 RULED: **ACCEPT** — eager-facade cycle independently reproduced on the REAL
  code via two chains (translate->pipeline->ebook->notes->story->profile:12 and
  lib.pipeline->characters->glossary->verify:88), both ImportError '_lang_name' from
  partially initialized lib.pipeline; §3.6 pins name lists, not eagerness; lazy facades
  preserve them exactly (22/21/5/10/7). DEVIATION 6 (assemble omission): **ACCEPT**, no
  other collisions. Deviations 2/3/4/5/7 verified and accepted.
  ONE LOW: file-formats.md:1296 still names lib/story (v021 rename-step prose); defining
  module is lib/story/recap.py; sibling sites :964/:1002 were updated, this one missed.
  Orchestrator cosmetic fix before commit.
- Conformance+correctness audit (qwen4-max fallback, bg_a0329d42): CLEAN pass — zero
  behavior change established. Evidence: independent AST+symtable inventory of all 16
  base modules vs new locations — dropped/added names EMPTY, all constants AST-identical
  except the 2 intended anchors, all 23 re.compile pattern+flags identical (implementer
  said 25; immaterial counting difference, equality holds); recursive docstring-stripped
  body comparison DIFF_DEFS=[]; fix.py bindings live-verified identical to base relative
  import resolution; pipeline function-local verify imports bind the same object;
  characters:193 verified; anchors live-resolve to identical absolute paths as base
  expressions, no un-listed anchors, autobuild spawn argv unchanged (6 scheduler
  scenarios captured); lazy facades 245/245 identity checks, package inits load ZERO
  submodules, name counts match §3.6; 23 standalone + 7 combined fresh-process import
  orders pass; LIVE DIFFERENTIAL: base tree extracted to temp, identical seeded battery
  in separate processes, byte-wise comparison modulo timestamps/tree-roots/interpreter —
  DIFF COUNT 0 across 16 case groups (styles/findings/store/balance/fix/autobuild/tn/
  recheck/verify/review.glossary/review.notes/recap/epub/assemble/cover) PLUS full
  module-constant dumps; model-dependent paths covered by the green gate suites; hygiene
  clean (zero prose comments, unresolved-global/dead-import sets identical, mutable state
  identical); CLI surface clean (translate.py = import block + 1 docstring; cli.md zero
  diff). All 7 deviations verified behavior-neutral. ONE LOW, convergent with seams lens:
  file-formats.md:1296 lib/story -> lib/story/recap.py.
- D3 dispositions: both audits CLEAN. Orchestrator cosmetic fix applied in checkout:
  file-formats.md:1296 lib/story -> lib/story/recap.py. Plan amended: §3.6 lazy-facade
  mechanism note; §8.29 (lazy facades ACCEPTED), §8.30 (D3 verified-neutral rewrites),
  §8.22 extended (fallback mechanism: agent config pins M4; explicit session key needed).
  D3 COMMITTED on scratch/domain-refactor: 51ed640 (62 files, +468/-165; 16 moves +
  5 lazy facades). Isolation verified clean after commit (main HEAD 7fd652e). Merge
  deferred to campaign end (P4).

## D4 dynamic round — dispatch and pins

- Implementer: vt-implementer (Flash), task bg_da3ba7dd (admitted — minimax quota
  restored for Flash; the advisor tool itself hit 2056 at ~19:35 and returned no
  advice, so D4 proceeded on orchestrator judgment per its fallback instruction).
- Plan wording conflict resolved and pinned in the brief: §4's "growth helpers ->
  pipeline.growth" is the D5 END state; D4's explicit instructions (twice) keep the 15
  growth functions IN chapter.py until D5. External growth callers reference
  pipeline.chapter.<fn> during D4; D5 moves them to growth.py and rewrites again.
  growth.py NOT created in D4.
- Pins: _run_chapter moves WHOLE (only cross-module name references prefixed;
  intra-chapter refs bare; loop/guards/init order untouched — D5 decomposes);
  _SKILL_TEMPLATES parent x3 -> x4 (currently pipeline.py:618) live-verified +
  test_template_assets re-base; facade LAZY per §8.29 with PipelineError alias identity
  (fatal_provider_errors:305); swapped names always module-object; chained tn_recheck
  swaps (:546 run_range, :867 _chat) migrate to defining objects; constant byte-comparison
  mandatory (10 large schema dicts = highest corruption risk); llm/consensus.py,
  story/recap.py, glossary/verify.py, review/*, story/profile.py legitimately receive
  import rewrites this phase; logs untouched; cli.md/_build_parser untouched.
- Implementer report (bg_da3ba7dd): pipeline.py (3083 lines, hash-verified vs 51ed640
  before starting) extracted via a scratch AST+tokenize script (deleted after use) into
  9 leaf modules + lazy PEP 562 facade; _run_chapter WHOLE in chapter.py with growth
  functions (no growth.py); token-level verbatim audit of every moved node: zero diffs
  beyond allowed module-object prefixes, the one anchor .parent insertion, and enumerated
  docstring path fixes; 29/29 constant comparisons equal (10 schemas as sorted-JSON bytes,
  5 regexes pattern+flags, anchor by resolved path); zero bare mapped-name residuals incl
  f-string interiors; 26 test suites + 15 production files rewritten; both tn_recheck
  chained swaps migrated (:534-553 run_range -> chapter, :866-879 _chat -> chat);
  dynamic seam check: chat._chat swap intercepted chapter.expand_glossary_terms.
- Implementer deviations (audit sign-off pending): (1) chapter.py imports state as
  state_mod (_run_chapter/growth locals named state shadow the submodule; same object,
  seam intact); (2) recap._default_chat imports chat as chat_mod (nested function named
  chat); (3) consensus.py except pipeline.PipelineError rewired to function-local
  from lib.errors import PipelineError (§4 new lookup; facade-except carve-out names
  translate only — translate keeps except pipeline.PipelineError x3 at 1639/1723/2747
  until D6); (4) unused pipeline package bindings dropped from verify/review-glossary/
  review-notes/recheck/profile import lines; (5) docstring-only accuracy fixes:
  errors.py, llm/errors.py, and the five D3 facade rationale paragraphs (their concrete
  cycle claims became false once pipeline.py's module-level imports ceased) + moved-
  docstring path fixes; (6) extraction via scratch script (exact-string tools cannot
  distinguish code tokens from docstring prose at this scale); (7) test_template_assets
  label 3c renamed (counts unchanged); (8) SKILL/README/AGENTS/EXAMPLES/maintenance/
  ingestion name no pipeline internals — no edits; frozen migrations untouched.
- Orchestrator pre-gate checks: isolation [ok] exit 0; frozen paths + logs + cli.md ZERO
  diff vs 51ed640; status exactly the reported surface; gen_cli_doc.py --check [ok] exit 0;
  _SKILL_TEMPLATES live-printed = <wt>/novel-translator/assets/templates (parent x4);
  identity chain pipeline.PipelineError is lib.errors.PipelineError is
  llm.errors._PipelineError = True.
- Mutation probe (orchestrator): test_patch_flow run() swap "state.save_state = tracing"
  -> "util.save_state = tracing" (wrong object): suite RED (saves timeline empty ->
  assertion failures + IndexError in case_5); restored -> 286/0 exit 0. The pipeline.state
  seam is live.
- Gate pre-fix run 1 (bg_32ee9b6e): 66 passed / 7 failed, 3544 checks. FIVE new
  failures: test_bom_tolerance, test_log_routing, test_overbind_autofix,
  test_status_degrade, test_tn_recheck (+ the 2 baseline reds). ROOT CAUSE (one class):
  Python name shadowing — the token-level prefix rewrite was syntactically correct but
  semantically wrong where a local/parameter/nested-def name equals a submodule name:
  (1) recheck.py make_chat's nested def chat: chat._chat resolves to the nested function
  (the recap._default_chat twin WAS aliased, this one missed); (2) translate.py:955/1003
  state = state.load_state(...) UnboundLocalError; (3) test_bom_tolerance case_4 tuple
  target state shadows the module; (4) test_overbind_autofix run() PARAMETER chat shadows
  the module (:128/129/140); (5) test_tn_recheck local chat = fake_chat_factory(...)
  assignments shadow the module at the :867-880 swap block. The token audit cannot see
  scope semantics — lesson recorded: prefix rewrites need an AST scope/shadowing sweep.
- Fix attempt 1/5 (task_append, activated bg_5d869014): COMPLETE. AST scope analysis
  (hoisted per-scope bindings, closure chains, all binding forms) over all 51 D4-touched
  files, 1453 scopes: 12 hits in 5 files — the 5 orchestrator-reported sites PLUS one
  extra (test_bom_tolerance case_5 :329 local templates Path shadowing
  templates._load_template). All fixed with import aliases only (state as state_mod,
  chat as chat_mod, templates as templates_mod); zero locals/parameters/keywords renamed;
  re-sweep 0 hits / 0 suspects. Fixed sites: recheck.py :37 import split + :71
  chat_mod._chat (nested def chat kept; chapter=chapter parameter untouched);
  translate.py :64 import split + :955/:1003 state_mod.load_state (local state kept);
  bom_tolerance :86/:196/:304/:313/:329; overbind :62/:128/:129/:140 (parameter fake stays
  RHS); tn_recheck :71/:867/:868/:880 (case_14 the only intersecting scope; 12 shadow
  bindings examined file-wide). FIXER ARTIFACT caught by mandatory post-fix read:
  bom :196 double-rewritten to state_mod_mod — corrected; checkout-wide _mod_mod grep
  zero. Code-object evidence: make_chat closure co_names=(chat_mod,_chat,schemas,
  NOTES_SCHEMA), co_freevars=(cfg,chapter,project_dir) — no chat self-reference;
  cmd_status co_names has state_mod with state still local. Self-checks green
  (py_compile, import smoke A/C/E incl translate + facade identity). Package modules
  verified clean internally (chapter.py state_mod holds; its 7 state locals carry no
  module refs).
- Gate post-fix run A (bg_09590ed6): 71 passed / 2 failed (73 scripts, 3739 checks) —
  identical to D1/D2/D3 baseline; all five shadowing failures resolved, full check count
  restored. cli.md --check re-run [ok]; isolation re-verified [ok].
- Gate post-fix run B (bg_891b3a31): IDENTICAL 71/2 3739. Stability confirmed (x2 rule).
  Fix loop closed at attempt 1/5.
- D4 audits first dispatched (M4 effort on): admission SUCCEEDED but both died on 2056
  within ~60s (bg_da635411 seams, bg_15bed4cb conformance) — the minimax quota is
  intermittent: Flash implementer calls worked at 19:40/20:10 while M4 audit requests
  hit the limit. Re-dispatched on the recorded session-model fallback key
  custom_provider:alibaba-token-plan/qwen4-max (same briefs): seams+conventions and
  conformance+correctness (independent shadowing-sweep re-verification, _run_chapter
  VERBATIM whole-body comparison, independent constant re-comparison, run_chapter
  end-to-end live differential): seams bg_37b2ee73, conformance bg_f3fc67fd.
- Conformance+correctness audit (qwen4-max fallback, bg_f3fc67fd): CLEAN pass,
  findings []. Evidence: AST inventory 94 base payloads = 93 §3.2 names + PipelineError
  alias, dropped/added/duplicates/misplaced all EMPTY (growth in chapter.py per pin);
  ZERO body diffs across every moved node incl _run_chapter WHOLE (ast.unparse after
  prefix normalization; loop/guards/init/budgets structurally identical); all constants
  equal (10 schemas via sorted-JSON bytes + live eval for the cross-referencing
  VERDICT/NOTES schemas; 5 regexes pattern+flags; anchor x3->x4 live base==new);
  independent symtable shadowing sweep: 551 alias-use sites, zero genuine defects
  (9 raw hits = function-local module imports, 7 = comprehension artifacts, 40 benign
  locals); 12 fix sites confirmed (make_chat co_names no chat self-ref); _mod_mod zero;
  facade 61 re-exports + PipelineError identity-equal, init side-effect-free, 4 import
  orders; LIVE DIFFERENTIALS: static 159/0, patch-window extras 61/0, refusal 6/0,
  END-TO-END run_chapter 70/0 (happy, FAITH-rejection full-retry TRANSLATE x2, PATCH
  round fired FAITH->PATCH->VALIDATE re-entry, chunked, oversized fail-fast 0 calls/3
  attempts/needs-review) — calls/prompts/max_tokens, state JSON, draft/translated/
  glossary/story_state/characters/notes artifacts, log-event sequences, console all
  byte-identical base vs new; hygiene clean (no dead imports/unresolved globals, zero
  # chars in package); mirrors + errors/D3-facade docstring updates accurate; CLI
  surface clean, cli.md independently re-checked [ok]. Limitation stated: refusal-floor
  sub-path covered by verbatim AST equivalence + green test_speech_gate x2, not live-
  seeded. Zero repo writes.
- Seams+conventions audit (qwen4-max fallback, bg_37b2ee73): CLEAN pass, no high/medium.
  Evidence: independent AST seam analyzer over 51 files / 1524 scopes — 430 pipeline
  attribute accesses (184 production) + 83 swaps: pin_mismatches/wrong_member_loads/
  wrong_object_swaps all EMPTY; every §4 row verified call-time on the pinned object with
  the suite swapping that same object (full row-by-row table in task output); independent
  shadowing sweep 0 hits/0 suspects (stronger rule than the fixer's; auditor caught and
  fixed a vacuous first sweep version via a zero-access sanity counter — honesty note
  recorded); aliases all bind defining submodules, zero import-time swapped-name bindings,
  zero facade name-imports; facade 62 names = 61 re-exports + PipelineError, init
  side-effect-free, 26 fresh-process import orders pass, facade Load sites exactly 4
  (translate excepts x3 at 1640/1724/2748 + fatal identity :305) — no call site; growth
  pin verified (15 functions in chapter.py, no growth.py, intra-chapter calls bare);
  live single-suite runs glossary_count 72/0 + tn_recheck 76/0; base pipeline.py zero
  prose comments claim verified; comment multiset diff added_comments_touched=[];
  mirrors + errors/D3-facade docstring updates accurate; frozen diff empty; _build_parser
  AST-identical; main HEAD 7fd652e, probe writes temp-only.
  ONE LOW: pre-existing prose # comments in test_tn_recheck:539-541,
  test_overbind_autofix:84-88, test_speech_gate:163-169/205,
  test_glossary_concurrent_edit:206 — baseline debt (§8.18/§0 clause 7: cleanup scoped to
  moved/created modules; these files got import-only rewrites), NOT introduced by D4.
  Disposition: recorded as baseline, no action.
- D4 dispositions: both audits CLEAN. No cosmetic fixes needed. Plan amended §8.31
  (shadowing defect class + fix + D5/D6 sweep lesson), §8.32 (D4 verified deviations).
  D4 COMMITTED on scratch/domain-refactor: 7844f16 (52 files, +2168/-1868; pipeline.py
  deleted, lib/pipeline/ 10 files created). Isolation verified clean after commit
  (main HEAD 7fd652e). Merge deferred to campaign end (P4).

## D5 dynamic round — dispatch and pins (behavior-risk peak)

- Implementer: vt-implementer (Flash), task bg_9a67a070 (admitted). Advisor consulted
  before dispatch (quota restored); its D5 pins embedded in the brief.
- Scope: extract growth.py (15 functions from chapter.py :81-787); decompose
  _run_chapter (chapter.py:826-1802) into context.py (ChapterRun: constructor + prepare()
  verbatim setup + verbatim closure methods) + stages.py (10 stage BODY functions);
  chapter.py keeps the EXACT heterogeneous loop (guards, post-FAITH block, PATCH-disabled
  guard, post-PATCH logic, both count_attempt=False restarts, failure tail); guards READ
  run attributes; cross-stage locals init at EXACT source points (resume semantics).
  F19: 4-tuple docstring + annotation fix (only sanctioned signature-text change).
- Equivalence oracle (F14): golden traces captured BEFORE decomposition from 7844f16;
  7 scenario classes must actually fire their claimed paths (PATCH round + VALIDATE
  re-entry, BOTH restarts, whipsaw RETURN, overbind retire, multi-chunk resume,
  fatal/exhausted); fixtures deterministic + portable (normalize tree roots/timestamps/
  run_id SHAPE per AGENTS.md clock race, sort sets, no absolute paths, runs from any cwd);
  new 74th script -> expected gate 72 passed / 2 baseline failed, 3739 + oracle checks,
  every existing suite count unchanged. Implementer mutation-proves the oracle;
  orchestrator will INDEPENDENTLY mutation-probe (PATCH == -> <= or stale-local guard).
- Inherited sweeps pinned: AST shadowing (D4 lesson) over new/rewritten files; constant
  byte-comparison (D2 lesson); growth seams incl verify_cascade:486 hasattr chapter->growth;
  facade growth names resolve from growth.py; context/stages collision check; lazy facade
  preserved; cli.md/frozen untouched.
- Audit plan: deepest of the campaign — 3 lenses (control-flow verbatim + equivalence incl
  independent fixture regeneration from base; seams+conventions+shadowing; oracle integrity
  + event-order/budgets). M4 first, session-key fallback if 2056.
- Implementer report (bg_9a67a070): growth.py byte-identical (15 functions);
  context.py ChapterRun (prepare + 11 verbatim closures); stages.py 10 stage bodies;
  chapter.py keeps the verbatim heterogeneous loop reading run attributes. Oracle
  (74th script, tests/test_pipeline_equivalence.py + 9 fixtures in
  tests/fixtures/pipeline_equivalence/): captured PRE-decomposition 53/53, post 53/53,
  PYTHONHASHSEED=12345 53/53; all 7 scenario classes fire their claimed paths (trace
  evidence per scenario in task output: patch_resolve shows patch_applied+patch_resolved
  with ONE attempt event = both restarts uncounted; resume_stage start_idx>0; whipsaw
  RETURN; overbind retire; fatal/exhausted propagation). The oracle CAUGHT TWO REAL
  DEFECTS during development (missing tpl_translation/tpl_glossary_cleanup run carriers
  -> NameError; post-PATCH block reading moved local job -> run.job carrier added) —
  exactly its purpose. Implementer mutation probe: VALIDATE guard <= -> < -> oracle red
  (3 patch_resolve failures) -> restore green. 22 moved regions constant-token identical;
  shadowing sweep 238 scopes 0 hits; F19 4-tuple annotation+docstring fixed; facade 10
  re-exports retargeted chapter->growth + _SUBMODULES += context,stages,growth; growth
  seams migrated incl verify_cascade:486 hasattr; residual chapter.<growthfn> sweep 0.
- Implementer deviations (audit sign-off pending): (1) extra run-attribute carriers
  beyond the brief's illustrative list, initialized at exact source points: run.pairs
  (loop head, BALANCE consumes), run.targets/run.patch_index/run.patch_budget/run.job
  (PATCH-body locals consumed by the post-PATCH block); (2) prepare() returns the
  early-outcome string for empty-source, _run_chapter reconstructs the exact 4-tuple;
  (3) function-local imports to break the package cycle: context.prepare imports chapter
  (STAGES/_STAGE_IDX), stages.validate imports chapter (_check_refusal_rate) — both stay
  pinned in chapter.py per §3.2; (4) stages.py aliases balance_mod/assemble_mod (stage
  function names collide with module names, §8.25 precedent); (5) prose-only stale-doc
  micro-fixes (glossary/verify.py:746 + 3 suite docstrings now name growth.*) + unused
  chapter import removed from test_glossary_context.
- Orchestrator pre-gate checks: isolation [ok] exit 0; frozen paths + logs + llm ZERO
  diff vs 7844f16; scope exactly as reported (10 modified + 3 new modules + oracle +
  fixtures); gen_cli_doc.py --check [ok] exit 0; oracle live from UNRELATED cwd (D:/)
  53/53 exit 0; fixture portability grep (checkout/temp/absolute paths) ZERO matches.
- INDEPENDENT orchestrator mutation probe (different guard than the implementer's):
  chapter.py:238 PATCH guard == -> <= : oracle RED (overbind/chunk-resume/stage-resume
  traces diverge, exit 1); restored -> 53/53 exit 0. Oracle mutation-proven on TWO
  distinct guards.
- Gate run A (bg_11df6bdb): 72 passed / 2 failed (74 scripts, 3792 checks) — exactly
  the predicted bar (3739 + 53 oracle); oracle PASS in-gate; only the baseline reds.
- Gate run B (bg_43660e95): IDENTICAL 72/2 3792. Stability confirmed (x2 rule).
- D5 audits dispatched (M4 effort on, all three ADMITTED — deepest of the campaign):
  bg_73bfaf73 control-flow verbatim + equivalence (incl INDEPENDENT fixture regeneration
  from base 7844f16 — anti-circularity — and a live differential beyond the fixture set);
  bg_b570ea16 seams+conventions+shadowing (independent AST sweep, growth seams, facade,
  alias audit, 6 touched suites diff review); bg_445b5a6c oracle integrity + event-order/
  budgets (normalization soundness, scenario-coverage evidence, perturbation sensitivity
  beyond the two guard probes, clock-race shape assertions). If any dies on 2056,
  re-dispatch on the session key. Results pending.
- Audit lens 2 (seams+conventions+shadowing, bg_b570ea16, M4): CLEAN PASS, zero
  findings. Independent AST sweep: pipeline 13 files/200 scopes/1325 uses → 0 hits;
  repo-wide 159 files/3733 scopes/12226 uses → 12 hits, ALL byte-identical to base
  and benign (new_only=[]). Growth seams closed: 15/15 __module__ in growth, zero
  residual chapter.<growthfn>/getattr sites, facade 10 re-exports identity-equal,
  all 15 growth defs ast.dump-identical to base, intra-growth bare calls identical
  to base and no suite swaps growth.* (nothing vacuous). Carrier map: every run.*
  read has a writer; stage-only carriers read only post-stage; stages.py:380-390
  assigns before try with except-path re-assigns → no AttributeError path.
  Empty-source early return precedes chapter_start exactly as base; _run_chapter
  reconstructs the same 4-tuple. Facade: 12 submodules / 61 re-exports / 0
  collisions, lazy init side-effect-free, 6 fresh-process import orders OK, no
  shim, flat module absent. Conventions: tokenize comment-multiset diff added=[]
  on all 10 modified files (baseline prose debt unchanged); mirrors carry no stale
  paths; frozen+cli.md zero diff; suite counts unchanged (31/12/26/73/43/100);
  oracle self-run from D:\ → 53/53. No suite references _run_chapter/ChapterRun or
  swaps stage functions. Alias audit clean (balance_mod/assemble_mod bind defining
  modules).
- Audit lens 1 (control-flow verbatim + equivalence, bg_73bfaf73, M4): CLEAN PASS,
  no behavior delta on any executable axis. Loop skeleton identical except the 4
  sanctioned PATCH-preamble lines moved to stages.patch; all heterogeneous guards,
  post-FAITH/post-PATCH blocks, both count_attempt=False restarts and the failure
  tail verbatim. Init points: __init__ writes ONLY the 9 constructor args;
  prepare() writes setup at base points; count_attempt=True at the same execution
  point; resume empirically reproduced at FAITH and (new scenario) GLOSSARY_EXPAND.
  All 10 stage bodies match base modulo docstrings/prefixes/moved lines; all 11
  closures diff=0; attribute-vs-local audit (the stale-local bug class): every
  cross-stage write is a run.X store, per-stage write/read sets match base exactly,
  free names only exc + documented local chapter import. growth.py byte-identical
  (0 diff lines, 15 functions); STAGES/_STAGE_IDX/_REFUSAL_FLOOR byte-identical;
  _check_refusal_rate/run_chapter/_chapter_subject/run_range byte-identical; F19
  4-tuple confirmed. ANTI-CIRCULARITY CLOSED: auditor regenerated all 9 fixtures
  from BASE 7844f16 via the oracle's --capture (53/53 on base) — ALL sha256-identical
  to the committed goldens; goldens encode base behavior, not the new code's.
  Cycle safety: 6 fresh-process import orders; stages-first does not load chapter;
  facade 61 keys preserved (10 re-pointed chapter->growth), _SUBMODULES additive.
  THREE out-of-fixture live differentials byte-identical base vs new:
  two_patch_rounds (1852 lines), validate_fail_then_ok (705), resume_glossary_expand
  (802). Portability independently confirmed (0 machine-local matches; the 529
  'Temp' hits are substrings of 'attempt'). Findings: 2 LOW, both pre-existing/
  outside D5 authorship: (L1) prose comments in translate.py + 2 touched test files
  — present at base (baseline debt, campaign rule: no action); (L2) main-tree
  untracked example/ + modified PLAN/AUDIT — orchestrator-owned uncommitted
  amendments by design; example/ is user sample-project data, left untouched.
- Audit lens 3 (oracle integrity + event-order/budgets, bg_445b5a6c, M4): oracle
  SOUND, NON-CIRCULAR, mutation-proven — but a strong sample, not a complete proof.
  Independently re-captured all 9 goldens from base 7844f16 (3rd anti-circularity
  confirmation, IDENTICAL). Determinism: 2 cwds x 2 hash seeds (12345/987654321)
  all 53/53; portability 0 machine-local + 0 partial-timestamp survivors; gate
  cannot self-capture (run_all passes no args); hermeticity confirmed (5 log flags
  in DEFAULTS, project layer pins them). Scenario coverage read from goldens: all 7
  classes fire claimed paths. Perturbation table: payload_fraction/drop_feedback/
  same-tier reorder/prompt_drift/budget all RED; control neutral. Budget semantics:
  10 sites byte-equivalent to base (_REFUSAL_FLOOR, limit expr, max_attempts,
  count_attempt triple, both restarts, patch_max_attempts, patch_budget, tail
  escalation, give-up, fix-retry grant). Suite counts unchanged; no unauthorized
  edit; conventions clean. FINDINGS (oracle-side, none hides a D5 regression —
  production verbatim per lenses 1-2, D5 touches neither logs nor findings code):
  M1 collect() omits logs/chapters/*/report.md + logs/findings.jsonl while docstring
  overclaims 'every artifact'; M2 scalar != conflates 1==True/1.0 (type_bool probe
  GREEN = blind spot); L1 no refusal scenario (_REFUSAL_FLOOR path unexercised,
  mitigated by test_speech_gate + constant byte-identical); L2 empty-source early
  return (the NEW decomposition path) unexercised (mitigated by cleanup_flow 6a-6d).
- DISPOSITION: FIX the oracle (permanent gate suite) rather than ship the holes.
  Fix round 1/5 dispatched (bg_b085ebcd, ORACLE ONLY — production untouched, so
  lenses 1-2 verdicts stand): M2 type-aware scalar compare + int-type evidence
  asserts (type_bool probe must go RED); M1 capture report.md + findings.jsonl with
  clock-race-safe normalization + docstring accuracy (artifact probe must go RED);
  L2 add empty_source scenario; L1 add refusal_stop IF reliably seedable else
  document limitation; RE-CAPTURE all fixtures from BASE (anti-circularity),
  determinism/portability, re-prove both guard mutations. Then gate x2 at the new
  bar (3739 + new oracle count), lens-3 re-audit, commit D5.
- Fix round 1 (bg_b085ebcd) DONE: M2 type-aware first_diff + JSON-round-trip +
  is_int evidence guards (type_bool probe RED new / GREEN old); M1 collect() now
  captures report.md (_norm_report: run_id/ISO/elapsed/root) + findings.jsonl,
  docstring corrected (artifact probe RED); L2 empty_source fixture (early-return
  path: needs-review, no LLM/verify, no translated file, no chapter_start);
  L1 refusal_stop fixture SEEDED (check_speech deterministic arithmetic, C1 refuse
  tier, 5 dropped speeches > floor 3 -> PipelineError). 11 fixtures re-captured
  from BASE; post-decomposition 67/67; both hash seeds + unrelated cwd green;
  both guard mutations re-proven. New count 67 (56 evidence + 11 fixtures);
  new bar 3739+67=3806, 74 scripts 72/2. Production untouched.
- ORCHESTRATOR INDEPENDENT CHECK CAUGHT A FLAKE fix round 1 missed: running the
  oracle repeatedly from D:/ with RANDOM hash seeds, resume_chunks OR resume_stage
  intermittently FAILS (66/1). Diff $.reports.CHAPTER_0001: golden outcome:
  translated/attempts:1 vs fresh outcome:crashed/attempts:0, both 'runs covered: 1'.
  Fixed seeds 12345/987654321/1/42/7 all green; random seeds sometimes red -> the
  flake moves between the two multi-invocation scenarios.
- ROOT CAUSE (confirmed in code, PRE-EXISTING production race, NOT a D5 regression):
  logger.py:205 run_id = time.strftime('%Y%m%d-%H%M%S')-command-pid (SECOND
  resolution + pid). _current() (logger.py:241-246) clears _paths when
  _run_path is None; drive() sets _run_path=None per invocation so each run_chapter
  call computes a fresh run_id. resume_chunks/resume_stage call run_chapter TWICE
  in ONE process (same pid); when both land in the SAME SECOND run_id is IDENTICAL
  -> both append to one logs/run-<id>.jsonl -> report.py tier1_rows(run_id) merges
  both runs' rows -> write_run_report header outcome/attempts order-ambiguous
  (crashed run1 vs translated run2). Straddling a second boundary gives distinct
  run_ids and a clean final-run report -> the intermittency. _now() is millisecond
  ISO (fine); run_id is the race. Base has the identical race; the original 53-check
  oracle never captured report.md so it was invisible — fix round 1's M1 exposed it.
  This is exactly the AGENTS.md-named run_id clock race.
- DISPOSITION: FIX via a test-side determinism seam (oracle-only, production
  untouched). Fix round 2/5 dispatched (bg_401b35d8): force a UNIQUE pid per
  invocation in drive() (os.getpid patched to a monotonic counter, restored in
  finally) so each run gets a distinct run_id even within a second -> report.md
  deterministically reflects the final run. Seam applied IDENTICALLY to base
  capture and new compare -> removes the race from both sides without masking any
  D5 difference; report.md still FULLY compared (no normalization of outcome).
  Re-capture all 11 from base with the seam; prove >=20 consecutive green RANDOM-
  seed runs + 2 fixed seeds + cwd; re-prove 4 sensitivity probes; document the
  pre-existing race in the docstring. Then gate x2 at 3806, lens-3 re-audit, commit.
- Fix round 2 (bg_401b35d8) DONE: drive() patches os.getpid to a monotonic unique
  value per invocation (restored in finally) -> distinct run_id even within a
  second -> each run owns its tier-1 file -> report.md deterministically reflects
  the final run (resume header now always translated/attempts:1). Seam in the
  shared oracle, applied identically to base capture + new compare; run_id
  normalized to <RUN_ID> so no compared value changes; report outcome/attempts
  still FULLY compared. Docstring documents the race + seam. Re-captured all 11
  from base WITH the seam (67/67 twice, sha256 byte-identical); post-decomposition
  67/67. Implementer: 20 consecutive random-seed runs GREEN=20 RED=0; fixed seeds
  12345/987654321 green; 4 probes re-proven (VALIDATE <=->< RED->GREEN, PATCH
  ==-><= RED->GREEN, M2 type_bool RED-new/GREEN-old, M1 artifact RED). Production
  untouched (oracle + fixtures only).
- ORCHESTRATOR INDEPENDENT determinism proof: 25 consecutive random-seed runs from
  D:/ -> GREEN=25 RED=0 (flake ELIMINATED, not rare). Guards byte-exact (<=
  VALIDATE chapter.py:155, == PATCH :230/:238). Production scope vs 7844f16 =
  verify.py + pipeline/__init__.py + chapter.py + translate.py (the D5
  decomposition; context/growth/stages untracked new) — fix rounds added nothing
  to production.
- Gate A dispatched (bg_21db8ddf, 74 scripts, expected 72/2 3806). Lens-3 RE-AUDIT
  dispatched on M4 (bg_9ee35bdd): verify M1/M2 fixes, the pid seam legitimacy
  (identical base/new, no masking, outcome fully compared), independent base
  re-capture sha256, >=15 random-seed determinism, L1/L2 scenario evidence,
  normalization/portability, sensitivity re-proofs, production-unchanged confirm.
  Lenses 1-2 verdicts stand (production unchanged). On green: commit D5.
- Gate A (bg_21db8ddf): 72 passed / 2 failed (74 scripts, 3806 checks) — exactly
  the predicted bar (3739 + 67 oracle). test_pipeline_equivalence PASS in-gate;
  only baseline reds (test_fix_guard 98/2 = 10e/10f; test_parser_project 15/20 =
  R:\Temp vs C:\PROGRA~3\Temp short-path). No new failures. Gate B dispatched
  (bg_437ae1ae) for the x2 stability rule.
- Lens-3 RE-AUDIT (bg_9ee35bdd, M4, completed on M4 — no fallback): fixed oracle
  SOUND, NON-CIRCULAR, DETERMINISTICALLY GREEN. M2 type-aware proven (1->True RED
  new / GREEN old, is_int guards). M1 proven (report.md outcome/attempts/findings
  content all RED on perturbation; logs inventory exact, no overclaim in capture).
  Clock race CONFIRMED PRE-EXISTING: auditor's own frozen-clock no-seam harness
  reproduced outcome:crashed/attempts:0 merged tier-1 on BOTH base 7844f16 and
  checkout (lib/logs 0 diff vs base) — not a D5 regression. Seam in shared drive()
  (:335-342, restored :362), identical base/new, run_id-><RUN_ID> (0 raw survivors),
  sensitivity probes ran WITH seam active and still RED -> masks nothing.
  Determinism: 24 fresh-process random-seed runs (20 D:/ + 4 temp cwd, each proven
  distinct via hash_randomization) ALL 67/67 + seeds 12345/987654321 green.
  ANTI-CIRCULARITY DECISIVE: independently regenerated all 11 goldens from base
  (1871-line base chapter.py resolved), base 67/67, SHA_DIFF_COUNT=0. L1/L2
  evidenced in goldens + fire in base; _REFUSAL_FLOOR/limit byte-identical.
  Normalization/portability clean (0 raw run_id/ISO/machine-local; the [A-Za-z]:
  hits are JSON escapes in prompt prose; shape-asserted not clock-equality; gate
  no-args cannot self-capture). Sensitivity re-proven via source-mutated module
  INJECTION (checkout never written): control 67/67, VALIDATE <=->< RED 64/3,
  PATCH ==-><= RED 46/21. Conventions clean (PEP 723 + suite docstring only;
  socket-guarded run 67/67 = no network). Production unchanged beyond D5
  decomposition (lib/logs/migrations/assets 0 diff).
- THREE LOW findings + dispositions:
  F1 (oracle FLOAT_SUB breadth): _norm_report's blanket \d+\.\d+ would mask non-time
    decimals (model ids glm-4.1, 'line 3.5', '98.5%'); LATENT today (goldens'
    report.md has no call rows, '_no model calls recorded_'). ACCEPT as documented
    precision limitation; correct the docstring overclaim ('only time-derived
    fields') to state the breadth + latent limitation. No comparison change.
  F2 (no llm_* rows): oracle stubs chat._chat BELOW llm_call/request/response
    emission, so those tier-1 shapes are outside the compared surface; BOUNDED
    (chat.py not in D5 change set; call args job/prompt/schema/max_tokens/chapter/
    arbitration ARE captured in calls list; real chat path covered by other gate
    suites). ACCEPT as documented bounded gap; correct docstring 'every logger
    event' to state llm_* rows are below the stub. No comparison change.
  F3 (chapter.py mtime 22:10:04 post-fix): explained by fix-round-2 guard-probe
    RESTORE (the only production touches were the temporary <=/== mutations,
    restored byte-exact). Content verified equivalent by lens 3 (every normalized
    guard verbatim in base onlyCur=[], both restarts preserved, _REFUSAL_FLOOR/
    limit byte-identical, residue scan all expected D5 constructs, oracle 67/67)
    + orchestrator guard check (<= VALIDATE :155, == PATCH :230/:238). ACCEPT/
    EXPLAINED; no pre-mutation blob recoverable (git fsck blocked) but content
    equivalence established. No action.
- Fix round 3 (PROSE-ONLY docstring accuracy for F1/F2) dispatched; inert (no
  comparison/count change), so gate B's 3806 holds. On gate B x2 + prose touch:
  plan amendments (D5 deviations + oracle design + gate bar 3806) -> commit D5.
- Gate B (bg_437ae1ae): IDENTICAL 72/2 3806 (74 scripts). x2 stability satisfied.
- Fix round 3 (prose-only docstring accuracy F1/F2, orchestrator edit — implementer
  task chain expired): two docstring overclaims corrected (llm_* rows below stub;
  FLOAT_SUB broad decimal breadth + latent limitation). Inert: oracle 67/67,
  py_compile clean, logic/fixtures untouched.
- Plan amendments added: §8.33 (D5 decomposition + accepted deviations), §8.34
  (oracle design + gate bar 74 scripts/72/2/3806 + 3 LOW limitations), §8.35
  (orchestrator-caught clock-race flake + pid-seam fix + AGENTS.md lesson).
- D5 COMMITTED: 5ae99b0 "D5: decompose _run_chapter (verbatim loop preserved) +
  growth extraction; equivalence oracle". Chain 7fd652e->f5d84bb->3951a73->
  51ed640->7844f16->5ae99b0. Isolation [ok] exit 0, main HEAD 7fd652e frozen.
  D5 change set: 10 modified + 3 new pipeline modules + oracle + 11 fixtures.
- NEXT: D6 commands package + thin entry (last implementation phase), then Dn
  whole-branch audit + P4 ff merge.

## D6 — commands package + thin entry (last implementation phase)

- Base: 5ae99b0 (D5). Pinned plan: §3.5 exhaustive translate.py->commands map
  (13 submodules: support/init/run/glossary/review/verify/notes/voice/status/
  logs/build/maintenance + facade), §4 seams, §5 D6 brief. Entry keeps bootstrap
  (1-72)/_build_parser (2142-2447)/resolve_project_dir (2447)/main (2718).
  CliError(73)/_fail(77) -> commands/support.py with OWN __file__-derived
  SKILL_ROOT/ASSETS_DIR/CATALOGUES_DIR/TEMPLATES_SRC_DIR (parents[3]=skill-root),
  NOT translate.SCRIPT_DIR. main() catch order EXACT (F3): CliError->2, LLMFatal->3,
  LLMExhausted->4 (retry_after_s), PipelineError->2, ValueError->2, LLMError->3,
  KeyboardInterrupt->130 (os._exit if consensus._ACTIVE_FANS), OSError->2. 27
  set_defaults via owning submodule objects; parser built at call time. D6 ends
  the pipeline.PipelineError facade carve-out (x3 1640/1724/2748 -> errors).
- Inherited lessons pinned in brief: D4 AST scope/shadowing sweep mandatory;
  D2 byte-compare moved constants (esp __file__-derived path VALUES); post-move
  read-back; seam rule (defining-module object at call time, swaps target same).
- Implementer dispatched (bg_0b1c1717, Flash, no effort). Acceptance suites:
  test_cli_doc/command_defaults/main_exit_codes/parser_project/migrate/git/
  epub_build/bom_tolerance/sync_config/init_reset/near_miss/sync. cli.md must NOT
  change. Orchestrator owns gate x2 + cli --check + isolation + audits + commit.
- Implementer report (bg_0b1c1717, Flash) DONE: 59 functions + 5 constants moved
  into 13 modules (12 family + lazy PEP 562 facade); entry reduced to 426 lines
  (bootstrap/_build_parser/resolve_project_dir/main). 60/60 moved bodies byte-
  identical to base 5ae99b0 + sanctioned rewrites (0 mismatches). support.py
  SKILL_ROOT=parents[3], all 4 constants resolve identically (geometric+live);
  review._SCRIPTS_DIR=parents[2]==base SCRIPT_DIR. main() catch order exact
  (main_exit_codes 36/0). 27 set_defaults via owning submodule objects; call-time
  parser; swap-before-main live (rc=99). Carve-out ended: 3 pipeline.PipelineError
  -> errors.PipelineError, 0 residual. AST shadowing sweep 88 files/1617 scopes,
  0 NEW hits (23 pre-existing baseline). 12 import orders; facade lazy/side-effect-
  free, no cmd_*/submodule collision, no commands->translate. cli.md/_build_parser
  byte-identical (cli_doc 22/0); frozen untouched. 22 acceptance suites green
  (734+ checks); parser_project 15/20 baseline. logs.py keeps local _log_jsonl
  (D1 shared.py has only _usage_tokens, per §3.5 conditional).
- Implementer deviations (6): (1) cmd_init moved VERBATIM not decomposed — §5 step/
  §8.23 say decompose, §3.5 exhaustive map + brief say verbatim; implementer
  followed §3.5 (zero-behavior-change, no cmd_init oracle); flags §5-vs-§3.5
  conflict. (2) FIFTH __file__ anchor review._SCRIPTS_DIR=parents[2] for
  cmd_review_fix's translate.py spawn (avoids importing translate.SCRIPT_DIR ->
  cycle F8); value verified == base. (3) 4 prose-only code-docstring fixes
  (config/project/store/shared) for D6-stale references; git diff docstring-only.
  (4) test_glossary_count:380 translate.config.DEFAULTS -> config.DEFAULTS (chained
  lib-module access through entry broke when slimmed entry dropped config import;
  retargeted to test's existing direct config import; caught by running suite,
  fixed, 72/0). (5) translate.py kept-region prose comments retained (bootstrap
  line_buffering, main exit-4) — pre-existing at D5 tip, baseline per D2-D5
  precedent; moved code comments stripped. (6) logs.py local _log_jsonl per §3.5.
- Orchestrator pre-gate checks: isolation [ok] exit 0 (main HEAD 7fd652e); scope =
  5 lib/entry files (4 prose + translate) + 21 suites + 13 new commands modules;
  frozen+cli.md ZERO diff; gen_cli_doc --check [ok] exit 0; catch order EXACT
  (translate.py:385 CliError/388 LLMFatal/391 LLMExhausted/403 PipelineError/
  406 ValueError/409 LLMError/412 KeyboardInterrupt/419 OSError); parser_project
  diff SEAM-ONLY (added init_mod import + ns.func is translate.cmd_migrate ->
  init_mod.cmd_migrate; NO check-logic change, 20 env failures untouched);
  support constants probe (with deps): SKILL_ROOT==skillroot, ASSETS==skillroot/
  assets exists, CATALOGUES/TEMPLATES_SRC exist, review._SCRIPTS_DIR==scripts,
  import translate OK. Base constants confirmed (SCRIPT_DIR=parent, SKILL_ROOT=
  SCRIPT_DIR.parent, ASSETS=SKILL_ROOT/assets, CATALOGUES=ASSETS/catalogues,
  TEMPLATES_SRC=ASSETS/templates, MARK_STATUSES tuple).
- Preliminary dispositions (audit sign-off pending): (1) ACCEPT verbatim cmd_init
  (zero-behavior-change bar; §5 decomposition aspirational, conflicts with goal —
  amend plan §5/§8.23 to verbatim). (2) ACCEPT fifth anchor (necessary cycle break,
  value identical; amend plan anchor list). (3) ACCEPT prose fixes (AGENTS.md
  stale-doc rule). (4) ACCEPT chained-access fix (seam rule, defining config;
  amend §4 to note chained translate.<libmodule> class). (5) ACCEPT kept-region
  baseline comments (D4 LOW precedent, no action). (6) ACCEPT local _log_jsonl.
  CONSTRAINT REFINEMENT: test_parser_project 'never edited' means never alter its
  check logic/baseline failures; seam-only retarget allowed when its referenced
  cmd seam moves (same as fix_guard) — D6 edit is seam-only, 15/20 unchanged.
- Gate A dispatched (bg_ccb7a5f3, 74 scripts, expected 72/2 3806 — D6 is seam-only
  migration, suite counts unchanged). THREE deepest M4 lenses dispatched (all
  admitted): bg_482f3324 conformance+correctness (exhaustive 60-body diff, constants,
  catch order, cmd_init verbatim, chained-access sweep); bg_3c95fa7a seams+
  shadowing+facade/cycle+conventions (independent AST sweep, 27 wirings, swap
  census, import orders, comment multiset, parser_project seam-only); bg_4a0dc75a
  live CLI behavioral differential (command battery base-vs-new exit codes/stdout/
  stderr, error paths exercising catch order esp LLMFatal/LLMExhausted ordering,
  swap-before-main liveness, func identity). M4 first; fallback session key if 2056.
  Results pending.
- M4 QUOTA (2056): all three lenses admitted but died mid-work (~23:10). Partial
  progress before death: conformance (bg_482f3324) 28 bodies byte-identical + 18
  equal-after-sanctioned-normalization, its normalizer over-stripped glossary./
  review. DOMAIN-package prefixes (false positives) — was re-running import-aware;
  seams (bg_3c95fa7a) AST sweep clean on 39 files with ONE candidate NEW hit it was
  about to inspect; CLI (bg_4a0dc75a) died early. Re-dispatched ALL THREE on the
  fallback session key custom_provider:alibaba-token-plan/qwen4-max (effort omitted
  — naming the parent session model keeps inherited effort): conformance
  bg_1b4e14dd (import-aware normalizer caution added), seams bg_77cd273f (chase the
  one candidate NEW hit + synthetic-shadow non-vacuous validation), CLI bg_62b6a92a.
  Gate A (bg_ccb7a5f3) still running. Fallback results pending.
- D6 lens 1 CONFORMANCE (bg_1b4e14dd, fallback qwen4-max): PASS, no high/medium.
  Import-aware AST normalizer (resolves prefixes through actual bindings, self-tests
  reject the M4 over-stripping trap): 60/60 bodies conform = 28 byte-identical + 32
  equal-after-sanctioned-rewrite + 0 genuine diffs. Sanctioned census only:
  support.X prefixing; cross-module defining objects (glossary_cmd._flip_confirmed/
  _run_cascade_verify, maintenance._print_replacement, status._report_*);
  errors.PipelineError x3 (base 1640/1724/2748); SCRIPT_DIR->_SCRIPTS_DIR (bare in
  commands/review.py). Domain prefixes glossary./review./notes. resolved to DOMAIN
  bindings, NOT stripped. Constants live-evaluated identical (SKILL_ROOT parents[3],
  ASSETS/CATALOGUES/TEMPLATES exist); MARK_STATUSES byte-identical; fifth anchor
  review._SCRIPTS_DIR parents[2]==base SCRIPT_DIR (spawn review.py:98). Entry 425
  lines, defs exactly {_build_parser,resolve_project_dir,main}; bootstrap/
  resolve_project_dir byte-identical; _build_parser equal after exactly 27 sanctioned
  set_defaults wirings + MARK_STATUSES->support.MARK_STATUSES (every flag/help/
  default/choice unchanged); cli.md frozen empty. main() catch order EXACT, every
  handler body byte-identical (only sanctioned PipelineError type change); llm/errors
  untouched (dual-subclass order intact). cmd_init VERBATIM confirmed. Deviation 4:
  glossary_count:380 config.DEFAULTS via existing direct import, live 72/0; sweep 88
  translate.X hits all legitimate, ZERO missed chained access. 4 lib docstring-only
  fixes (code-AST identical after strip). Frozen empty; facade lazy 24 re-exports/
  12 submodules/no collision; zero commands->translate imports; live import smoke
  exit 0; 0 prose comments in 13 new modules; NO test weakened (net check/assert
  delta 0 across 21 suites); git status before==after.
  TWO LOW: (F1) plan §5 step/§8.23 say decompose cmd_init vs §3.5 verbatim —
  orchestrator amend §5/§8.23 to pin verbatim (no cmd_init oracle, decomposition
  unverifiable against zero-behavior-change; verbatim correct). (F2)
  test_retry_lazy_clear:104 pre-existing baseline prose comment text-retargeted
  (translate.py->commands.run) not removed — inert baseline-debt maintenance, cleanup
  scope is moved/created modules not test files, net logic delta 0. ACCEPT both
  (F1 amend plan; F2 accept inert baseline retarget, AGENTS.md stale-doc rule).
- D6 lens 2 SEAMS+SHADOWING+FACADE/CYCLE+CONVENTIONS (bg_77cd273f, fallback): CLEAN
  PASS, one LOW nit. Independent AST sweep 39 files/1020 scopes (+26 base/1005):
  0 attribute-access module shadows in new code, 3 bare-name suspects, new_only=[];
  synthetic non-vacuous proof (param/nested-def/comp-target detected). CHASED
  candidate: the 3 suspects are `chapter` PARAMS in test_verify_cascade stubs
  (Stub.chat:159/160, confirms.responder:167) — bare-name data uses, never
  chapter.<attr>, byte-identical to base -> pre-existing benign (prior M4 candidate
  location not in ledger; these are the only new-code suspects, new_only=[] proves
  no new shadow). Moved-function/module-name collision class: none (aliases
  verify_mod/glossary_cmd/profile_mod/styles_mod/state_mod/llm_core/probe/extract
  avoid). 27/27 wirings via owning submodule objects; LIVE swap-on-owning-module
  fires rc=99, swap-on-FACADE does NOT rc=0 (proves main wires defining submodule).
  Swap census all defining modules; production callers support.X module-object;
  zero from-translate/facade-targeting/stale swaps. Cycle: zero commands->translate;
  support/review own-__file__ anchors; facade lazy side-effect-free (0 submodules on
  import), 24/24 re-export identities, 0 collisions, 14/14 import orders. Conventions:
  13 new modules 0 prose comments; translate.py 9 prose comments byte-identical
  baseline added=[]; 4 lib fixes docstring-only added=[]; tests added=[] EXCEPT the
  one nit. Doc mirrors clean; cli.md frozen. parser_project seam-only live 15/20
  baseline, 10c func-identity PASS. Frozen empty. Live main_exit_codes 36/0 (catch
  order incl LLMExhausted->4 + retry_after_s).
  ONE LOW: test_retry_lazy_clear:104 reworded a pre-existing prose comment INSIDE
  individual test case_lazy_clear (translate.py->commands.run) -> comment-multiset
  added non-empty, breaches added=[] bar AND AGENTS.md 'never comment an individual
  test'. Accurate fix = delete (not retarget).
- DISPOSITION + FIX (D6 fix round 1, trivial inert prose, orchestrator edit): REMOVED
  the 2-line prose comment from test_retry_lazy_clear case_lazy_clear (AGENTS.md:
  test name+assertions are the spec; function-local import pattern self-evident).
  Verified: suite 5/0 exit 0; only # lines now the PEP 723 block (1-4); added=[]
  vs base (removed 2, added 0). Both lenses' LOW nit resolved. Comment removal is
  inert -> gate count unchanged.
- Gate B (bg_6a57e159): IDENTICAL 72/2 3806 (74 scripts), only baseline reds. x2
  stability satisfied. D6 gates A/B both green at the established bar.
- D6 lens 3 LIVE CLI DIFFERENTIAL (bg_62b6a92a, fallback): CLEAN PASS on behavior.
  TWO independent batteries (fast in-process 64 probes/tree + slow real-subprocess
  66 probes) corroborate every decisive result. CLI surface: 31 --help probes
  byte-identical rc0/0. Catch order all 8 lanes base==new byte-identical incl
  retry_after_s=42 hint; REAL triggers glossary search ""/logs 999/5-1 -> CliError/
  PipelineError 2/2; injection matrix CliError2/LLMFatal3/LLMExhausted4(+hint)/
  PipelineError2/ValueError2/LLMError3/OSError2/KB130; ORDERING PROVEN THROUGH REAL
  PIPELINE (patch lib.llm.core.chat, drive translate --chapters 1): deep:fatal rc
  3/3 (not 2), deep:exhausted rc 4/4 (not 2/3) — LLMFatal/LLMExhausted caught before
  PipelineError/LLMError lanes. KB both branches: fans1 os._exit(130) stdout empty,
  fans0 RETURNED 130. Happy paths byte-identical (status/glossary/migrate --dry-run/
  sync-config/util replace/logs/styles/ping offline/init after shape-normalizing git
  hashes). Swap liveness owning-module 99/99, stale-name control base77/new0 (binding
  moved). Func identity 29/29 ns.func IS owning module attr, modules match §3.5.
  Markers [ok]/[warn]/[FAIL]/[dry-run]/[init]/[replace] unchanged. Honest scope:
  ValueError/OSError/plain-LLMError injection-driven (support loaders wrap them into
  CliError; stage guards absorb LLMError) — no unwrapped real CLI trigger offline.
  ONE LOW: migrate --dry-run stderr delta = baseline SyntaxWarning in FROZEN
  migrations/v010.py:3 (invalid escape sequence in prose comment), emitted only on
  fresh compile; gate-cached worktree holds v010.cpython-312.pyc suppressing it,
  pristine git-archive base recompiles+emits. PROVEN environmental via
  PYTHONPYCACHEPREFIX fresh-compile (both emit identical warning, only root prefix
  differs); v010.py source identical base==new. ACCEPT baseline/environmental
  (frozen-file prose debt + bytecode-cache asymmetry, §8.21 precedent; NOT a D6
  regression, no action — v010 frozen).
- ALL THREE D6 LENSES CLEAN PASS. LOWs disposed: comment retarget REMOVED (fix 1,
  5/0, added=[]); plan cmd_init conflict -> amend §5/§8.23 to verbatim; v010
  SyntaxWarning ACCEPT baseline. D6 commit-ready (gates A/B x2 72/2 3806).
- Plan amendments DONE: §5 D6 step pins cmd_init VERBATIM; §8.23 amended (only
  _run_chapter D5 function-level decomposition; cmd_init verbatim, conflict
  resolved); §8.36 (D6 decomposition + 6 accepted deviations), §8.37 (chained
  translate.<libmodule> seam class + parser_project seam-only refinement + comment
  removal fix), §8.38 (D6 gates/audits + v010 baseline acceptance).
- D6 COMMITTED: 303e10c "D6: commands package; cycle broken; exact catch order;
  translate.py reduced to parser+main+bootstrap". Chain 7fd652e->f5d84bb(D1)->
  3951a73(D2)->51ed640(D3)->7844f16(D4)->5ae99b0(D5)->303e10c(D6). Working tree
  clean; isolation [ok] exit 0, main HEAD 7fd652e frozen. Change set: 26 modified
  (5 lib/entry + 21 suites) + 13 new commands modules.
- ALL IMPLEMENTATION PHASES D1-D6 COMPLETE. NEXT: Dn whole-branch audit (cumulative
  diff 7fd652e->303e10c vs pinned goal) -> P4 ff merge to main + gate in main +
  worktree remove + branch -d + final docs commit (PLAN/AUDIT amendments).

## Dn — whole-branch audit (cumulative 7fd652e->303e10c, pre-merge)

- Two holistic cross-phase lenses dispatched on M4 (bg_5a2323f9 goal+conformance,
  bg_eaab2253 seams+mirrors) — BOTH died immediately on quota 2056 (M4 exhausted).
  Re-dispatched on fallback session key: bg_8398a499 (goal achievement + holistic
  conformance: domain map vs §3, cli.md/frozen zero diff, oracle green, dedup
  verdicts, gate bar 3739->3806 +1 script, cross-phase import graph acyclic/no shim,
  provider-routing quality untouched) and bg_161bf097 (repo-wide seam census, retired-
  path sweep, >=10 import orders, comment policy across ALL created modules added=[],
  doc-mirror consistency cross-phase, facade re-export integrity, frozen). Results
  pending. On clean: P4 ff merge.
- Dn lens A GOAL+CONFORMANCE (bg_8398a499, fallback): CLEAN PASS, ZERO findings,
  "clear for P4 ff-merge". Domain tree matches §3.1 exactly: 9 packages
  (commands 13/pipeline 13/llm 9/glossary 4/review 5/notes 3/story 4/ebook 5/logs
  logger+report+shared+dashboard{collect,render}); flat remainders config/project/
  errors/characters/replace/vcs; text.py absent; characters.py flat (v021 import
  resolves); 22 old flat modules D/R, no re-export stubs; lib/__init__ 0 bytes (no
  shim). Zero behavior change: cli.md empty diff; entry defs exactly {_build_parser,
  resolve_project_dir,main}; oracle SELF-RUN from unrelated cwd 67/0 exit 0 (all 11
  scenarios fire); CLI differential 7/7 byte-identical (stdout+stderr+rc incl error
  path glossary search "" rc2/2); catch-order MRO LLMFatal/LLMExhausted->LLMError->
  PipelineError intact live; templates/styles/catalogues empty. Dedup confirmed:
  _usage_tokens consolidated logs/shared.py:16 (both base bodies executable-identical;
  callers dashboard/collect:486/551 + report:185 use shared._usage_tokens); KEEP-
  SEPARATE genuinely different (_finding/_model_findings/write_report/_esc x3/
  _oneline/_strip_fence(s)/read_jsonl NOT unified). Frozen/no migration: migrations
  empty; config.py PROSE-ONLY (DEFAULTS/PROVIDER_DEFAULTS values untouched). Gate bar
  74 scripts (73+1 oracle)/11 fixtures/67 checks=3806; ledger 72/2 3806 x2 D5/D6.
  Cross-phase: zero commands->translate edges (F8 broken); no shim/sys.modules hack;
  errors.PipelineError is llm_errors._PipelineError live (carve-out resolved); static
  cycle edges decided runtime-safe by live import translate IMPORT_OK; zero prose
  comments in package modules; doc mirrors zero retired-path refs. Provider routing
  intact (no demotion/trim/collapse); cmd_init verbatim per amendment.
  TWO plan-sanctioned behavior-neutral deviations (NOT findings): characters.py
  import-only rewrite (from lib.glossary import store; store.contextual:194, F7/§2);
  assets/dashboard/report.js:6 comment-only retarget (D1 cosmetic; assets/dashboard
  NOT in frozen set templates|styles|catalogues).
- Dn lens B SEAMS+MIRRORS+CYCLES+CONVENTIONS (bg_161bf097, fallback): CLEAN PASS,
  no high/medium. Repo-wide AST census: 6267 module-attr accesses, 394 swaps (52
  distinct module.attr pairs), 0 facade call sites, 0 facade stores/dels, 0 facade
  name-imports, 0 translate.cmd_*, 0 production name-import hazards, 0 swap defining-
  module mismatches. Only direct facade attr site = test_fatal_provider_errors:305
  pipeline.PipelineError (alias-identity assertion LOAD, not call/swap). Retired-path
  sweep ZERO (18 truly-retired names no hits; 9 package names resolve to packages not
  stubs). Import cycles: 6 static module-object cycles (llm core<->backends<->probe;
  pipeline patching<->chunking) SANCTIONED call-time-resolved (§8.27, probe.py:9-13
  docstring, literal "openai" default); function-local cycle-breaks context.py:49 +
  stages.py:217; commands NEVER import translate (review.py:98 subprocess spawn via
  fifth anchor); 26/26 fresh-process import orders succeed. Comment policy: every
  created package module ZERO prose comments; added multiset = exactly ONE §8.27
  config.py:77 reword; moved modules stripped baseline prose to 0 (store 7->0, verify
  5->0, consensus 16->0, logger 3->0, findings 14->0); test_retry_lazy_clear 2->0
  (§8.37c removal). Doc mirrors: config.py DEFAULTS/PROVIDER_DEFAULTS keys+values
  UNTOUCHED (prose-only); file-formats.md path retargets all resolve to real defs
  (templates._load_template:225, chunking._escalated_cap:35, retry.ZAI_FATAL_CODES:25,
  errors.LLMFatal/Exhausted:17/39, collect.collect:672, glossary.command_for_finding:
  336, recap.load_state:54); 0 genuine stale refs; SKILL/README/maintenance/ingestion
  correctly unchanged. Facade integrity 162/162 identities (pipeline 61/glossary 22/
  review 21/notes 5/story 10/ebook 7/commands 24/llm 7/logs 5); 7 lazy facades
  side-effect-free; llm/logs EAGER (D1/D2 §8.29 sanctioned); PipelineError alias true;
  §8.25 collisions omitted (llm.probe/ebook.assemble submodules). Frozen: migrations+
  cli.md+assets/templates EMPTY.
  THREE LOW (transparency/reconciliation, all authorized/outside-lens, no goal
  violation): (F1) config.py:77 comment reword crosses strict added=[] by 1 — §8.27
  sanctioned D2 verified-neutral, §8.18 grandfathers config:60-80 baseline, net prose
  17->17. ACCEPT authorized. (F2) dispatch frozen list over-broad: characters.py
  (F7/§2 seam retarget) + assets/dashboard/report.js (comment retarget, asset dir NOT
  in frozen set) modified; TRUE frozen set migrations+cli.md+assets/templates EMPTY.
  ACCEPT authorized behavior-neutral (brief imprecision, not code defect). (F3) main
  working tree uncommitted PLAN/AUDIT + untracked example/ — orchestrator living
  ledger, HEAD frozen 7fd652e, skill source/tests CLEAN, ff merge unaffected (branch
  doesn't touch PLAN/AUDIT). ACCEPT outside-lens by design.
  Auditor reconciled TWO brief over-generalizations: llm/logs facades EAGER not lazy
  (§8.29); frozen asset set templates|styles|catalogues not all assets. Code correct
  per plan; brief imprecision only.
- BOTH Dn LENSES CLEAN PASS. Campaign verified zero-behavior-change, goal achieved.
  CLEAR FOR P4 FF MERGE. All findings across D1-D6+Dn disposed (accepted/authorized/
  fixed); no unresolved high/medium anywhere.

## P4 — fast-forward merge + cleanup + final docs commit

- Advisor consulted before merge: rate-limited (2056), "continue with your own
  judgement" — proceeded on the thorough audit evidence (6 phases + Dn, all clean).
- Pre-merge checks: main HEAD 7fd652e == merge-base(HEAD, scratch) -> true ff;
  main status only M PLAN/AUDIT + ?? example/ (novel-translator/tests clean); branch
  diff 7fd652e..303e10c for PLAN/AUDIT/docs/example EMPTY (branch doesn't touch docs).
- FF MERGE DONE: git merge --ff-only scratch/domain-refactor -> main HEAD 303e10c.
  Full chain on main: 7fd652e->f5d84bb(D1)->3951a73(D2)->51ed640(D3)->7844f16(D4)->
  5ae99b0(D5)->303e10c(D6). Working tree: merged code + uncommitted PLAN/AUDIT +
  untracked example/ intact (merge didn't touch them).
- main cli.md check: gen_cli_doc --check [ok] exit 0 (byte-identical).
- main confirmation gate dispatched (bg_fd7a5216, expect 74 scripts 72/2 3806).
- main confirmation gate (bg_fd7a5216): 72 passed / 2 failed (74 scripts, 3806
  checks) — exactly the bar, only baseline reds (test_fix_guard 10e/10f,
  test_parser_project 20 short-path). Merged main tree passes.
- CLEANUP DONE: git worktree remove (exit 0); git branch -d scratch/domain-refactor
  (deleted, was 303e10c); worktree list shows only main; scratch branch gone.
- FINAL DOCS COMMIT: 1e5cfe1 "Campaign docs: domain-refactor plan amendments + full
  audit ledger (D1-D6 implemented, Dn whole-branch audited clean, P4 ff-merged)"
  (2 files, +1065/-8). example/ left UNTRACKED (user sample-project data, not
  committed). main working tree clean except ?? example/.
- CAMPAIGN COMPLETE. Final main HEAD 1e5cfe1 (code chain ...->303e10c D6 + docs
  commit). Goal achieved: duplicated functions consolidated (_usage_tokens; genuinely-
  different pairs kept separate), code split into 9 domain packages + flat remainders,
  ZERO behavior change (cli.md byte-identical, exit codes/markers unchanged, project
  data shapes unchanged, no migration, consensus fan-out intact). 74 gate scripts
  72/2 3806 (base 73/71/2 3739 + the D5 equivalence oracle 67 checks). Every phase
  gate x2 green + audits clean; Dn whole-branch both lenses clean; no unresolved
  high/medium finding anywhere. M4 audit model attempted first each phase (user
  directive); quota 2056 fallback to session key used at D3/D4/D6/Dn (temporary
  workaround, recorded).
- Gate A (bg_ccb7a5f3): 72 passed / 2 failed (74 scripts, 3806 checks) — identical
  to D5 bar. Only baseline reds (test_fix_guard 10e/10f, test_parser_project 20
  short-path); test_pipeline_equivalence PASS in-gate; ALL D6-migrated suites PASS
  (sync_config/migrate/main_exit_codes/command_defaults/init_reset/near_miss/sync/
  git/epub_build/bom_tolerance/glossary_count/etc.). No new failures. Gate B
  dispatched for x2 stability.
